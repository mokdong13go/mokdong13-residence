#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
목동13단지 실거주지 주소 확인 웹앱

- 소유자 페이지 (/)   : 동-호수 + 소유주명으로 실거주지 주소 확인
- 관리자 페이지 (/admin) : 비밀번호 입력 후 엑셀 업로드 및 소스 데이터 열람/필터
"""

import io
import os
import csv
import json
import re
import time
import base64
import hashlib
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

from flask import (
    Flask, request, session, redirect, url_for,
    render_template, jsonify, flash, send_file
)
from werkzeug.utils import secure_filename
import openpyxl

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

# 한국 표준시 (업로드 일시 표기용)
KST = timezone(timedelta(hours=9))

# 업로드된 소스 데이터가 저장되는 위치
#   - *.enc : 암호화 저장 (DATA_KEY 설정 시)
#   - 구버전 평문(source.json / source.xlsx)도 읽기는 호환 지원
DATA_JSON = os.path.join(DATA_DIR, "source.json")          # 구버전 평문(호환용)
DATA_XLSX = os.path.join(DATA_DIR, "source.xlsx")          # 구버전 평문(호환용)
DATA_JSON_ENC = os.path.join(DATA_DIR, "source.json.enc")  # 암호화 저장
DATA_XLSX_ENC = os.path.join(DATA_DIR, "source.xlsx.enc")  # 암호화 저장

# 접속/조회 로그 (JSONL, 한 줄에 한 건)
ACCESS_LOG = os.path.join(DATA_DIR, "access.log")

# GPT 상담 정리 CSV (지도 표시용 실거주지 데이터)
GPT_CSV = os.path.join(
    BASE_DIR, "주소 업데이트 TM", "목동13단지_주소정리.csv"
)
# 지오코딩 결과 캐시 (주소 -> 위/경도). 반복 호출·요금 절감용.
GEOCACHE_JSON = os.path.join(DATA_DIR, "geocache.json")

# VWorld 지오코딩 API 키 (무료 발급: https://www.vworld.kr). 환경변수로 주입.
VWORLD_KEY = os.environ.get("VWORLD_KEY", "")

# 관리자 비밀번호 (환경변수로 재정의 가능)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "mokdong13")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "mokdong13-dev-secret-change-me")
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50MB


# ---------------------------------------------------------------------------
# 저장 데이터 암호화 (Fernet / AES-128-CBC + HMAC)
# ---------------------------------------------------------------------------
# 암호화 키는 환경변수 DATA_KEY 로 주입한다. 디스크에 키를 저장하지 않으므로
# 서버 파일이 통째로 유출돼도 키가 없으면 복호화할 수 없다.
#   - DATA_KEY: 정식 Fernet 키 또는 임의 패스프레이즈(PBKDF2로 파생)
#   - 미설정 시: 개발 편의를 위해 평문 저장으로 동작(경고 출력)
_DATA_KEY_RAW = os.environ.get("DATA_KEY", "")
# 로그 개인정보 해시용 솔트 (없으면 DATA_KEY 또는 시크릿키에서 파생)
_LOG_SALT = os.environ.get("LOG_SALT", _DATA_KEY_RAW or app.secret_key).encode("utf-8")


def _derive_fernet(raw):
    """DATA_KEY 값을 Fernet 키로 변환. 정식 키면 그대로, 아니면 PBKDF2 파생."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        Fernet(raw.encode("utf-8"))          # 정식 Fernet 키인지 검사
        return raw.encode("utf-8")
    except Exception:
        pass
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"mokdong13-data-key-salt-v1",
        iterations=200_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(raw.encode("utf-8")))


_FERNET_KEY = _derive_fernet(_DATA_KEY_RAW)
_fernet = Fernet(_FERNET_KEY) if _FERNET_KEY else None

if _fernet is None:
    print(
        "\033[33m[경고] DATA_KEY 환경변수가 없어 소스 데이터를 평문으로 저장합니다.\n"
        "       공식 운영 시 반드시 DATA_KEY를 설정하세요.\n"
        "       키 생성: python3 -c \"from cryptography.fernet import Fernet; "
        "print(Fernet.generate_key().decode())\"\033[0m"
    )


# ---------------------------------------------------------------------------
# 접속/조회 로그
# ---------------------------------------------------------------------------
def _hash_pii(value):
    """민감 식별정보(주민/사업자번호 앞6자리 등)를 해시마스킹.
    원문은 로그에 남기지 않고, 솔트를 섞은 SHA-256 앞 12자리만 남긴다."""
    v = (value or "").strip()
    if not v:
        return ""
    h = hashlib.sha256(_LOG_SALT + v.encode("utf-8")).hexdigest()
    return "h:" + h[:12]


def _client_ip():
    """프록시 뒤에 있을 수 있으므로 X-Forwarded-For 우선."""
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.remote_addr or ""


def write_log(event, **fields):
    """
    접속/조회 로그 1건을 JSONL로 기록.
    - 이름·동·호: 원문 그대로 기록
    - 주민/사업자번호 앞6자리(birth6): 해시마스킹하여 기록(원문 미저장)
    """
    entry = {
        "ts": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
        "event": event,
        "ip": _client_ip(),
        "ua": (request.headers.get("User-Agent", "") or "")[:200],
    }
    # birth6 는 반드시 해시마스킹
    if "birth6" in fields:
        entry["birth6_hash"] = _hash_pii(fields.pop("birth6"))
    entry.update(fields)
    try:
        with open(ACCESS_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        # 로그 실패가 서비스 중단으로 이어지지 않도록 방어
        app.logger.warning("로그 기록 실패: %s", e)


def read_logs(limit=500):
    """최근 로그를 최신순으로 읽어 반환."""
    if not os.path.exists(ACCESS_LOG):
        return []
    rows = []
    with open(ACCESS_LOG, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    rows.reverse()
    return rows[:limit]

# ---------------------------------------------------------------------------
# 엑셀 컬럼 정의 (조건.rtf 기준, 0-based index)
# ---------------------------------------------------------------------------
COL = {
    "시행자지정": 0,   # A
    "조합원연번": 1,   # B
    "조합원대표": 2,   # C
    "묶음": 3,         # D
    "연번": 4,         # E
    "부번": 5,         # F
    "소유지번": 6,     # G
    "동": 7,           # H
    "호": 8,           # I
    "이름": 9,         # J
    "소유형태": 14,    # O
    "다물권자": 15,    # P
    "대표자": 16,      # Q
    "생년월일사업자번호": 17,  # R (생년월일/사업자등록번호)
    "등기상주소": 21,  # V
    "실거주지": 22,    # W
    "우편번호": 23,    # X
}

EXPECTED_HEADER = {
    0: "시행자 지정",
    1: "조합원연번",
    2: "조합원 대표",
    7: "동",
    8: "호",
    9: "이름",
    22: "실거주지",
    23: "우편번호",
}


# ---------------------------------------------------------------------------
# 유틸
# ---------------------------------------------------------------------------
def _clean(v):
    """셀 값을 정규화된 문자열로."""
    if v is None:
        return ""
    s = str(v).strip()
    if s in ("-",):
        return ""
    return s


def _front6(v):
    """
    생년월일/사업자등록번호에서 앞 6자리 숫자만 추출.
    예: '691022-2******' -> '691022', '110111-0090037' -> '110111'
    개인정보 보호를 위해 앞 6자리 외에는 저장하지 않는다.
    """
    s = _clean(v)
    if not s:
        return ""
    digits = re.sub(r"\D", "", s.split("-")[0])
    return digits[:6]


def _is_watermark(row):
    """A열에 워터마크/안내문이 섞인 행인지 판별."""
    a = _clean(row[COL["시행자지정"]]) if len(row) > 0 else ""
    # 'O' / 'X' 가 아닌 긴 텍스트는 워터마크 혹은 안내문
    if a and a not in ("O", "X") and len(a) > 2:
        return True
    return False


def parse_workbook(file_stream):
    """
    엑셀 스트림을 읽어 행 리스트(dict)로 변환.
    반환: (records, warnings)
    """
    wb = openpyxl.load_workbook(file_stream, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], ["빈 파일입니다."]

    header = rows[0]
    warnings = []
    # 헤더 검증
    for idx, expected in EXPECTED_HEADER.items():
        actual = _clean(header[idx]) if idx < len(header) else ""
        if actual != expected:
            warnings.append(
                f"컬럼 {chr(65 + idx)}: 기대값 '{expected}', 실제값 '{actual}'"
            )

    records = []
    for row in rows[1:]:
        if row is None:
            continue
        if _is_watermark(row):
            continue
        # 완전히 빈 행 건너뛰기
        if all(_clean(c) == "" for c in row):
            continue

        def g(key):
            i = COL[key]
            return _clean(row[i]) if i < len(row) else ""

        rec = {
            "시행자지정": g("시행자지정"),
            "조합원연번": g("조합원연번"),
            "조합원대표": g("조합원대표"),
            "동": g("동"),
            "호": g("호"),
            "이름": g("이름"),
            "소유형태": g("소유형태"),
            "다물권자": g("다물권자"),
            "대표자": g("대표자"),
            "등기상주소": g("등기상주소"),
            "실거주지": g("실거주지"),
            "우편번호": g("우편번호"),
            # 생년월일/사업자번호는 앞 6자리만 저장 (본인 확인용)
            "앞6자리": _front6(row[COL["생년월일사업자번호"]])
            if COL["생년월일사업자번호"] < len(row) else "",
        }
        # 최소한 동/호/이름 중 하나라도 있어야 유효
        if rec["동"] == "" and rec["호"] == "" and rec["이름"] == "":
            continue
        records.append(rec)

    return records, warnings


def load_records():
    """저장된 소스 데이터 로드. 암호화본(.enc) 우선, 없으면 구버전 평문."""
    # 1) 암호화 저장본
    if _fernet is not None and os.path.exists(DATA_JSON_ENC):
        with open(DATA_JSON_ENC, "rb") as f:
            raw = _fernet.decrypt(f.read())
        payload = json.loads(raw.decode("utf-8"))
        return payload.get("records", []), payload.get("meta", {})
    # 2) 구버전 평문 (호환). 암호화 키가 있으면 다음 저장 때 .enc로 전환됨.
    if os.path.exists(DATA_JSON):
        with open(DATA_JSON, "r", encoding="utf-8") as f:
            payload = json.load(f)
        return payload.get("records", []), payload.get("meta", {})
    return None, None


def save_records(records, meta):
    """소스 데이터 저장. DATA_KEY가 있으면 암호화(.enc), 없으면 평문."""
    payload = json.dumps(
        {"records": records, "meta": meta}, ensure_ascii=False
    ).encode("utf-8")
    if _fernet is not None:
        with open(DATA_JSON_ENC, "wb") as f:
            f.write(_fernet.encrypt(payload))
        # 평문 잔재 제거 (구버전 파일이 남아 있으면 삭제)
        for p in (DATA_JSON,):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
    else:
        with open(DATA_JSON, "w", encoding="utf-8") as f:
            f.write(payload.decode("utf-8"))


# ---------------------------------------------------------------------------
# 실거주지 확인 핵심 로직
# ---------------------------------------------------------------------------
def _postal_from_record(rec):
    """
    우편번호 칸 표시용. X열(우편번호) 실제 값만 사용한다.
    X열이 비어 있으면 공란으로 둔다. (주소 끝의 [12345]는
    실거주지 주소 칸에 그대로 남기므로 여기서 추출하지 않는다.)
    """
    x = rec.get("우편번호", "")
    if not x:
        return ""
    m = re.search(r"\d{5}", x)
    return m.group(0) if m else x


def _residence_from_record(rec):
    """
    실거주지 표시용.
    엑셀 원본 그대로 반환한다. 주소 끝에 [12345] 형식의 우편번호가
    적혀 있으면 떼지 않고 그대로 남긴다.
    """
    return rec.get("실거주지", "").strip()


def _has_postal(rec):
    """
    우편번호 칸(X열)에 실제 값이 있는지 판정. → 100% 판정 기준.
    주소 끝의 [12345] 형식은 100% 기준에서 제외한다.
    (우편번호 칸이 공란이면 30%/80%로 정확도를 재계산한다.)
    """
    return _postal_from_record(rec) != ""


def _has_residence_text(rec):
    """실거주지 주소 칸에 내용이 있는지(우편번호 유무와 무관)."""
    return _residence_from_record(rec) != ""


_ADDR_KEEP = re.compile(r"[가-힣0-9]+")


def _addr_norm_loose(s):
    """
    주소 느슨 비교용 정규화: 한글·숫자만 남기고 그 외(공백·쉼표·괄호·
    대괄호 우편번호·영문 등)는 모두 제거한다.
    예) '…목동동로 100, 1301동 103호(신정동,…)'
        '…목동동로 100 1301동 103호 [08096]'
        → 두 값의 괄호/쉼표/우편번호 차이를 무시하고 비교.
    """
    return "".join(_ADDR_KEEP.findall(s or ""))


def _residence_accuracy_no_postal(rec):
    """
    우편번호 칸(X열)이 공란인데 실거주지 주소는 있는 경우의 정확도.
      - V열(등기상주소) ≈ W열(실거주지) (느슨 비교 동일) → '30%'
      - 다르면 → '80%'
    반환: (accuracy, accuracy_class)
    """
    reg = _addr_norm_loose(rec.get("등기상주소", ""))
    res = _addr_norm_loose(rec.get("실거주지", ""))
    if reg and reg == res:
        return "30% (등기상주소와 동일)", "low"
    return "80% (우편번호 미확인)", "mid"


def lookup(records, dong, ho, name, birth6=""):
    """
    조건.rtf 2번 로직 구현.
    반환 dict:
      ok, message, result(대표자/주소 등), group(동일 B값 전체 라인)
    birth6: 생년월일/사업자등록번호 앞 6자리 (본인 확인용)
    """
    dong = _clean(dong)
    ho = _clean(ho)
    name = _clean(name)
    birth6 = re.sub(r"\D", "", _clean(birth6))[:6]

    # 1) 입력과 일치하는 행 찾기 (동-호-이름). 이름은 공백 무시 비교.
    def norm(s):
        return s.replace(" ", "")

    matched = [
        r for r in records
        if r["동"] == dong and r["호"] == ho and norm(r["이름"]) == norm(name)
    ]
    if not matched:
        return {
            "ok": False,
            "message": "입력하신 동-호수 / 소유주명과 일치하는 데이터가 없습니다. 다시 확인해 주세요.",
        }

    # 1-2) 본인 확인: 생년월일/사업자등록번호 앞 6자리 대조
    #   - 데이터에 앞 6자리가 등록된 경우에만 검증한다.
    #   - 등록되어 있는데 입력값이 없거나 일치하지 않으면 차단.
    has_registered_6 = any(r.get("앞6자리") for r in matched)
    if has_registered_6:
        if not birth6:
            return {
                "ok": False,
                "message": "본인 확인을 위해 생년월일/사업자등록번호 앞 6자리를 입력해 주세요.",
            }
        if not any(r.get("앞6자리") == birth6 for r in matched):
            return {
                "ok": False,
                "message": "생년월일/사업자등록번호 앞 6자리가 일치하지 않습니다. 다시 확인해 주세요.",
            }

    # 확인 대상자: 시행자 지정(A)='O' 인 사람
    target = next((r for r in matched if r["시행자지정"] == "O"), None)
    if target is None:
        return {
            "ok": False,
            "message": "해당 소유자는 시행자 지정(확인 대상) 명단에 포함되어 있지 않습니다. 시행자 지정동의서 작성 부탁드립니다.",
        }

    b_value = target["조합원연번"]

    # 동일 B값(조합원연번)을 가지는 전체 라인
    if b_value:
        group = [r for r in records if r["조합원연번"] == b_value]
    else:
        group = matched[:]

    res = resolve_residence_for_group(group, fallback=target)
    return {
        "ok": True,
        "dong_ho": f"{target['동']}-{target['호']}",
        "rep_name": res["rep_name"],
        "residence": res["residence"],
        "postal": res["postal"],
        "accuracy": res["accuracy"],
        "accuracy_class": res["accuracy_class"],
        **({"shared_name": res["shared_name"]} if res.get("shared_name") else {}),
        "group": _format_group(group),
    }


def resolve_residence_for_group(group, fallback=None):
    """
    조합원연번 그룹 하나에 대해 소유자 페이지와 동일한 로직으로
    실거주지/우편번호/정확도를 산출한다. (소유자 조회·엑셀 다운로드 공용)

    반환: rep_name, residence, postal, accuracy, accuracy_class, [shared_name]
    """
    # 대표자(조합원 대표 C='O') 행 찾기 — 기본 대상
    rep = next((r for r in group if r["조합원대표"] == "O"), None)
    if rep is None:
        # 대표가 지정되어 있지 않으면 fallback(입력자 본인 또는 그룹 첫 행)
        rep = fallback if fallback is not None else (group[0] if group else None)

    rep_name = rep["이름"] if rep else ""

    # 2-1) 대표자 행에 우편번호(X열)가 있으면 → 100%(대표자)
    if rep is not None and _has_postal(rep):
        return {
            "rep_name": rep_name,
            "residence": _residence_from_record(rep),
            "postal": _postal_from_record(rep),
            "accuracy": "100% (대표자)",
            "accuracy_class": "rep",
        }

    # 2-2) 대표자 행에 우편번호가 없을 때:
    #      같은 B값 & C='X' 인 공유자 행 중 우편번호가 있으면 그것을 사용 → 100%(공유자)
    shared = next(
        (r for r in group if r["조합원대표"] == "X" and _has_postal(r)),
        None,
    )
    if shared is not None:
        return {
            "rep_name": rep_name,
            "residence": _residence_from_record(shared),
            "postal": _postal_from_record(shared),
            "accuracy": "100% (공유자)",
            "accuracy_class": "shared",
            "shared_name": shared["이름"],
        }

    # 2-3) 우편번호는 없지만 실거주지 주소가 있는 경우 → 30% / 80% 로 재계산.
    #      대표자 행 우선, 없으면 같은 B값 중 실거주지 주소가 있는 행을 사용.
    src = None
    src_shared = False
    if rep is not None and _has_residence_text(rep):
        src = rep
    else:
        cand = next(
            (r for r in group
             if r["조합원대표"] == "X" and _has_residence_text(r)),
            None,
        )
        if cand is not None:
            src = cand
            src_shared = True

    if src is not None:
        accuracy, accuracy_class = _residence_accuracy_no_postal(src)
        out = {
            "rep_name": rep_name,
            "residence": _residence_from_record(src),
            "postal": "",
            "accuracy": accuracy,
            "accuracy_class": accuracy_class,
        }
        if src_shared:
            out["shared_name"] = src["이름"]
        return out

    # 실거주지 정보 없음
    return {
        "rep_name": rep_name,
        "residence": "",
        "postal": "",
        "accuracy": "확인 불가 (데이터 없음)",
        "accuracy_class": "none",
    }


def _dong_ho_sort_key(r):
    """소유지 동-호 정렬용 키. 동, 호 각각 숫자 우선(오름차순), 비숫자/빈값은 뒤로."""
    def part(v):
        s = str(v or "").strip()
        if s.isdigit():
            return (0, int(s), "")
        return (1, 0, s)
    return (part(r.get("동")), part(r.get("호")))


def _format_group(group):
    """하단 표: 소유지 동-호(정렬), 이름, 소유형태, 다물권자, 대표자, 실거주지, 우편번호"""
    out = []
    for r in sorted(group, key=_dong_ho_sort_key):
        out.append({
            "dong_ho": f"{r['동']}-{r['호']}",
            "이름": r["이름"],
            "소유형태": r["소유형태"],
            "다물권자": r["다물권자"],
            "대표자": r["조합원대표"],
            "실거주지": _residence_from_record(r),
            "우편번호": _postal_from_record(r),
        })
    return out


# ---------------------------------------------------------------------------
# GPT 상담 CSV 로딩 + 주소 정규화 (지도 표시용)
# ---------------------------------------------------------------------------
# 단지 기준 좌표 (목동신시가지 13단지, 양천구 목동동로 100 일대)
COMPLEX_ADDR = "서울특별시 양천구 목동동로 100"
COMPLEX_LABEL = "목동신시가지아파트 (단지 내)"


def _clean_gpt_addr(raw):
    """
    GPT 상담 주소 문자열을 지오코딩이 잘 되도록 정규화한다.
      - '(단지 내)', 괄호 메모 제거
      - '단지 내'/'내부거주'처럼 단지 주소를 뜻하면 단지 기준주소로 치환
      - 끝의 우편번호 [12345] 제거
    반환: (정규화주소, is_complex)  is_complex=단지 내 거주 플래그
    """
    s = _clean(raw)
    if not s:
        return "", False
    s = re.sub(r"\[\d{5}\]", "", s).strip()
    low = s.replace(" ", "")
    # '단지 내'만 적힌 경우 → 단지 기준주소
    if low in ("단지내", "목동동로100(단지내)", "목동동로100") or (
        "단지내" in low and "동" not in low and "호" not in low
    ):
        return COMPLEX_ADDR, True
    is_complex = "단지내" in low or "목동동로100" in low
    # 괄호 안 메모/단지표기 제거 (주소 지오코딩 방해 요소)
    s = re.sub(r"\(\s*단지\s*내\s*\)", "", s)
    s = s.strip(" ,")
    return s, is_complex


def load_gpt_rows():
    """
    GPT 상담 정리 CSV를 읽어, 주소가 있는 행만 리스트로 반환.
    각 행: dong_ho, name, raw_addr, addr(정규화), is_complex, bigo, investigator
    """
    if not os.path.exists(GPT_CSV):
        return []
    rows = []
    with open(GPT_CSV, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            raw_addr = _clean(row.get("실거주지(변경주소)"))
            if not raw_addr:
                continue  # 지도에는 주소가 있는 건만
            addr, is_complex = _clean_gpt_addr(raw_addr)
            rows.append({
                "dong_ho": _clean(row.get("동-호수")),
                "name": _clean(row.get("소유자명")),
                "raw_addr": raw_addr,
                "addr": addr,
                "is_complex": is_complex,
                "bigo": _clean(row.get("비고")),
                "investigator": _clean(row.get("조사자/시간")),
            })
    return rows


# ---------------------------------------------------------------------------
# 지오코딩 (VWorld) + 디스크 캐시
# ---------------------------------------------------------------------------
def _load_geocache():
    if not os.path.exists(GEOCACHE_JSON):
        return {}
    try:
        with open(GEOCACHE_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return {}


def _save_geocache(cache):
    with open(GEOCACHE_JSON, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)


def _vworld_geocode(addr, kind):
    """
    VWorld Geocoder API 호출. kind: 'road'(도로명) | 'parcel'(지번).
    반환: (lat, lng, matched_road_addr) 또는 None.
    """
    if not VWORLD_KEY:
        return None
    params = {
        "service": "address",
        "request": "getcoord",
        "version": "2.0",
        "crs": "epsg:4326",
        "type": "ROAD" if kind == "road" else "PARCEL",
        "address": addr,
        "format": "json",
        "key": VWORLD_KEY,
    }
    url = "https://api.vworld.kr/req/address?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    try:
        if data.get("response", {}).get("status") != "OK":
            return None
        result = data["response"]["result"]
        point = result["point"]
        lat = float(point["y"])
        lng = float(point["x"])
        # 도로명 변환 결과 (refined address)
        road = data["response"].get("refined", {}).get("text", "")
        return lat, lng, road
    except (KeyError, TypeError, ValueError):
        return None


def geocode(addr):
    """
    주소 → {lat, lng, road, source}. 캐시 우선, 미스 시 VWorld 호출.
    도로명(ROAD) 먼저 시도, 실패하면 지번(PARCEL)으로 재시도.
    실패 시 {'lat': None, ...} 반환(캐시에도 기록해 재호출 방지).
    """
    addr = (addr or "").strip()
    if not addr:
        return {"lat": None, "lng": None, "road": "", "source": "empty"}

    cache = _load_geocache()
    if addr in cache:
        return cache[addr]

    result = {"lat": None, "lng": None, "road": "", "source": "fail"}
    for kind in ("road", "parcel"):
        hit = _vworld_geocode(addr, kind)
        if hit:
            lat, lng, road = hit
            result = {"lat": lat, "lng": lng,
                      "road": road or "", "source": kind}
            break
        time.sleep(0.05)  # API 과호출 방지

    cache[addr] = result
    _save_geocache(cache)
    return result


def build_map_points(limit=None):
    """
    GPT 주소 행을 지오코딩해 지도용 포인트 리스트로 변환.
    반환: (points, stats)
    """
    rows = load_gpt_rows()
    if limit:
        rows = rows[:limit]
    points = []
    ok = fail = complex_cnt = 0
    for r in rows:
        geo = geocode(r["addr"])
        if r["is_complex"]:
            complex_cnt += 1
        if geo["lat"] is not None:
            ok += 1
        else:
            fail += 1
        points.append({
            "dong_ho": r["dong_ho"],
            "name": r["name"],
            "raw_addr": r["raw_addr"],
            "addr": r["addr"],
            "road": geo["road"],
            "is_complex": r["is_complex"],
            "bigo": r["bigo"],
            "investigator": r["investigator"],
            "lat": geo["lat"],
            "lng": geo["lng"],
            "geocoded": geo["lat"] is not None,
        })
    stats = {
        "total": len(points),
        "geocoded": ok,
        "failed": fail,
        "complex": complex_cnt,
        "has_key": bool(VWORLD_KEY),
    }
    return points, stats


# ---------------------------------------------------------------------------
# 라우트 — 소유자 페이지
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    records, meta = load_records()
    has_data = records is not None and len(records) > 0
    return render_template("index.html", has_data=has_data, meta=meta or {})


@app.route("/api/lookup", methods=["POST"])
def api_lookup():
    records, _ = load_records()
    if not records:
        return jsonify({"ok": False, "message": "아직 소스 데이터가 등록되지 않았습니다. 관리자에게 문의하세요."})
    payload = request.get_json(force=True, silent=True) or {}
    dong = payload.get("dong", "")
    ho = payload.get("ho", "")
    name = payload.get("name", "")
    birth6 = payload.get("birth6", "")
    result = lookup(records, dong, ho, name, birth6)

    # 조회 로그 기록 (이름·동·호는 원문, 앞6자리는 해시마스킹)
    write_log(
        "lookup",
        dong=dong, ho=ho, name=name, birth6=birth6,
        ok=bool(result.get("ok")),
        accuracy=result.get("accuracy", ""),
        message=("" if result.get("ok") else result.get("message", "")),
    )
    return jsonify(result)


# ---------------------------------------------------------------------------
# 라우트 — 지도 (GPT 상담 실거주지 도로명변환 + 지도 표시)
# ---------------------------------------------------------------------------
@app.route("/map")
def map_page():
    # 지도 페이지도 민감 실거주지 데이터를 다루므로 관리자 로그인 필요
    if not admin_logged_in():
        return redirect(url_for("admin"))
    rows = load_gpt_rows()
    return render_template(
        "map.html",
        total=len(rows),
        has_key=bool(VWORLD_KEY),
    )


@app.route("/api/map/points")
def api_map_points():
    """GPT 상담 실거주지 주소를 지오코딩해 지도용 포인트로 반환."""
    if not admin_logged_in():
        return jsonify({"ok": False, "message": "인증이 필요합니다."}), 403
    try:
        limit = int(request.args.get("limit", 0)) or None
    except ValueError:
        limit = None
    points, stats = build_map_points(limit=limit)
    return jsonify({
        "ok": True,
        "points": points,
        "stats": stats,
        "complex_addr": COMPLEX_ADDR,
    })


# ---------------------------------------------------------------------------
# 라우트 — 관리자 페이지
# ---------------------------------------------------------------------------
def admin_logged_in():
    return session.get("admin") is True


@app.route("/admin", methods=["GET", "POST"])
def admin():
    if request.method == "POST" and not admin_logged_in():
        pw = request.form.get("password", "")
        if pw == ADMIN_PASSWORD:
            session["admin"] = True
            write_log("admin_login", ok=True)
            return redirect(url_for("admin"))
        else:
            write_log("admin_login", ok=False)
            flash("비밀번호가 올바르지 않습니다.", "error")
            return render_template("admin_login.html")

    if not admin_logged_in():
        return render_template("admin_login.html")

    records, meta = load_records()
    return render_template(
        "admin.html",
        meta=meta or {},
        count=len(records) if records else 0,
    )


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin", None)
    return redirect(url_for("admin"))


@app.route("/admin/upload", methods=["POST"])
def admin_upload():
    if not admin_logged_in():
        return jsonify({"ok": False, "message": "인증이 필요합니다."}), 403

    file = request.files.get("file")
    if not file or file.filename == "":
        return jsonify({"ok": False, "message": "파일이 선택되지 않았습니다."})
    if not file.filename.lower().endswith((".xlsx", ".xlsm")):
        return jsonify({"ok": False, "message": "xlsx 형식의 엑셀 파일만 업로드할 수 있습니다."})

    raw = file.read()
    try:
        records, warnings = parse_workbook(io.BytesIO(raw))
    except Exception as e:
        return jsonify({"ok": False, "message": f"엑셀 파싱 실패: {e}"})

    if not records:
        return jsonify({"ok": False, "message": "유효한 데이터 행을 찾지 못했습니다."})

    # 원본 xlsx 저장 (DATA_KEY가 있으면 암호화본 .enc, 없으면 평문)
    if _fernet is not None:
        with open(DATA_XLSX_ENC, "wb") as f:
            f.write(_fernet.encrypt(raw))
        if os.path.exists(DATA_XLSX):
            try:
                os.remove(DATA_XLSX)
            except OSError:
                pass
    else:
        with open(DATA_XLSX, "wb") as f:
            f.write(raw)
    meta = {
        "filename": secure_filename(file.filename),
        "count": len(records),
        "uploaded_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
    }
    save_records(records, meta)

    write_log("upload", ok=True, filename=meta["filename"], count=len(records))

    return jsonify({
        "ok": True,
        "message": f"{len(records)}건의 데이터를 등록했습니다. (업데이트 {meta['uploaded_at']})",
        "warnings": warnings,
        "count": len(records),
    })


@app.route("/admin/data")
def admin_data():
    """소스 데이터 조회 (필터 지원)."""
    if not admin_logged_in():
        return jsonify({"ok": False, "message": "인증이 필요합니다."}), 403

    records, _ = load_records()
    if not records:
        return jsonify({"ok": True, "rows": [], "total": 0})

    # 필터 파라미터
    q = (request.args.get("q") or "").strip()
    dong = (request.args.get("dong") or "").strip()
    si = request.args.get("시행자지정", "")
    dae = request.args.get("조합원대표", "")

    def text_hit(r):
        """검색어(q)가 해당 행 자체에 매칭되는지."""
        hay = " ".join([
            r["이름"], r["동"], r["호"], r["조합원연번"],
            r["실거주지"], r["등기상주소"],
        ])
        return q in hay

    # 검색어가 있으면: 직접 매칭된 행의 조합원연번(B)을 모아,
    # 같은 연번을 가진 행 전체를 결과에 포함한다.
    related_bnos = set()
    if q:
        for r in records:
            if text_hit(r) and r["조합원연번"]:
                related_bnos.add(r["조합원연번"])

    def match(r):
        # 드롭다운 필터는 모든 행에 그대로 적용
        if dong and r["동"] != dong:
            return False
        if si and r["시행자지정"] != si:
            return False
        if dae and r["조합원대표"] != dae:
            return False
        # 텍스트 검색: 직접 매칭되었거나, 같은 조합원연번 그룹에 속하면 포함
        if q:
            if text_hit(r):
                return True
            if r["조합원연번"] and r["조합원연번"] in related_bnos:
                return True
            return False
        return True

    def mark(r):
        """검색 시, 직접 매칭 여부를 표시용으로 덧붙인다."""
        if not q:
            return r
        return {**r, "_직접매칭": text_hit(r)}

    filtered = [mark(r) for r in records if match(r)]

    # 검색 시에는 같은 조합원연번끼리 인접하도록 정렬
    # (연번 숫자 오름차순, 연번 없는 행은 뒤로)
    if q:
        def sort_key(r):
            b = r["조합원연번"]
            try:
                return (0, int(b))
            except (ValueError, TypeError):
                return (1, 0) if b == "" else (1, 0)
        filtered.sort(key=sort_key)

    # 동 목록 (필터 드롭다운용)
    dong_list = sorted({r["동"] for r in records if r["동"]})

    # 페이지네이션
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    per = 100
    start = (page - 1) * per
    page_rows = filtered[start:start + per]

    return jsonify({
        "ok": True,
        "rows": page_rows,
        "total": len(filtered),
        "all_total": len(records),
        "page": page,
        "per": per,
        "dong_list": dong_list,
    })


def _bno_sort_key(b):
    """조합원연번 정렬용 키 (숫자 우선 오름차순, 비숫자/빈값 뒤로)."""
    try:
        return (0, int(b), "")
    except (ValueError, TypeError):
        return (1, 0, str(b))


def build_residence_rows(records):
    """
    조합원연번별로 묶어 소유자 페이지와 동일한 로직으로
    실거주지/우편번호/정확도를 산출한 행 리스트를 만든다.

    - 대상: 소유자 페이지에서 조회 가능한 '시행자 지정(A)=O'가
      포함된 조합원연번 그룹만 포함 (조회 로직과 동일 범위).
    """
    # 조합원연번별 그룹핑 (연번이 있는 행만)
    groups = {}
    for r in records:
        b = r["조합원연번"]
        if not b:
            continue
        groups.setdefault(b, []).append(r)

    rows = []
    for b in sorted(groups.keys(), key=_bno_sort_key):
        group = groups[b]
        # 소유자 페이지는 시행자 지정 O만 조회 가능 → 그룹에 O가 없으면 제외
        target = next((r for r in group if r["시행자지정"] == "O"), None)
        if target is None:
            continue
        res = resolve_residence_for_group(group, fallback=target)
        rows.append({
            "조합원연번": b,
            "소유지 동-호수": f"{target['동']}-{target['호']}",
            "대표자명": res["rep_name"],
            "실거주지 주소": res["residence"],
            "우편번호": res["postal"],
            "정확도": res["accuracy"],
        })
    return rows


@app.route("/admin/download")
def admin_download():
    """조합원연번별 실거주지/정확도 결과를 엑셀로 다운로드."""
    if not admin_logged_in():
        return jsonify({"ok": False, "message": "인증이 필요합니다."}), 403

    records, meta = load_records()
    if not records:
        return jsonify({"ok": False, "message": "등록된 데이터가 없습니다."}), 400

    rows = build_residence_rows(records)
    write_log("download", ok=True, count=len(rows))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "실거주지_조회결과"

    headers = ["조합원연번", "소유지 동-호수", "대표자명", "실거주지 주소", "우편번호", "정확도"]
    ws.append(headers)
    # 헤더 스타일
    from openpyxl.styles import Font, PatternFill, Alignment
    header_fill = PatternFill("solid", fgColor="E3E8EF")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    for r in rows:
        ws.append([r[h] for h in headers])

    # 열 너비 자동(간단) 설정
    widths = [12, 16, 14, 50, 12, 18]
    from openpyxl.utils import get_column_letter
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    stamp = (meta or {}).get("uploaded_at", "")
    stamp = re.sub(r"[^0-9]", "", stamp)[:12] or "export"
    fname = f"실거주지_조회결과_{stamp}.xlsx"

    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=fname,
    )


# 로그 이벤트 한글 라벨
_EVENT_LABEL = {
    "lookup": "소유자 조회",
    "admin_login": "관리자 로그인",
    "upload": "데이터 업로드",
    "download": "결과 다운로드",
}


@app.route("/admin/logs")
def admin_logs():
    """접속/조회 로그 조회 (최신순). 이름·동·호는 원문, 앞6자리는 해시."""
    if not admin_logged_in():
        return jsonify({"ok": False, "message": "인증이 필요합니다."}), 403

    event = (request.args.get("event") or "").strip()
    logs = read_logs(limit=1000)
    if event:
        logs = [l for l in logs if l.get("event") == event]

    # 표시용으로 이벤트 한글 라벨 추가
    for l in logs:
        l["event_label"] = _EVENT_LABEL.get(l.get("event", ""), l.get("event", ""))

    return jsonify({
        "ok": True,
        "logs": logs,
        "total": len(logs),
        "encrypted": _fernet is not None,
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=True)
