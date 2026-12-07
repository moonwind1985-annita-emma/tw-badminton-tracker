#!/usr/bin/env python3
"""tw-badminton-tracker 自動巡檢、官方 PDF 名單解析與防呆審計工具 (Personal Antigravity Tool)

專為個人版 Antigravity（個人反重力）設計的獨立零依賴 CLI 工具，內建五大鐵則：
  1. 義學名單防呆：僅官方正式賽程/籤表/秩序冊始可解鎖填入 yixueEntries，否則強制上鎖。
  2. 專屬網址鐵則：100% 留專屬深層頁（opid / LAPGO slug / 官方 PDF），禁止通用首頁。
  3. 排除非比賽營隊：自動濾除訓練營、冬夏令營、育樂營、培訓班。
  4. 即時截標優先：優先偵測平台即時關閉報名、額滿提前截止與賽期異動。
  5. 合規紅線：僅呼叫公開合法端點；對 Cloudflare (RaceGo) 與登入牆 (FB) 絕不繞過，
     改列於人工/瀏覽器待檢佇列，搭配書籤擷取與本機 PDF 解析達成零截圖協作。

用法：
  python3 badminton_patrol.py patrol [--index index.html] [--out patrol_report.md]
  python3 badminton_patrol.py scan-pdf <local.pdf | https://.../file.pdf> [--keyword 義學]
  python3 badminton_patrol.py validate [--index index.html]
  python3 badminton_patrol.py bookmarklet
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_INDEX_URL = (
    "https://raw.githubusercontent.com/moonwind1985-annita-emma/"
    "tw-badminton-tracker/main/index.html"
)
CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 鐵則 #3：非正式比賽營隊 & 非國小羽球排除關鍵字
EXCLUDED_CAMP_KEYWORDS = (
    "訓練營", "冬令營", "夏令營", "育樂營", "培訓班",
    "體驗營", "講習", "研習", "暑期營", "寒假營", "裁判講習", "教練講習",
)
EXCLUDED_NON_ELEMENTARY_KEYWORDS = (
    "桌球", "排球", "籃球", "網球", "足球", "壁球", "匹克球",
    "大專院校", "大專盃", "醫大盃", "老馬盃", "EMBA", "全國羽球排名賽",
    "中等學校運動會", "全中運", "社會工作相關科系",
)

# 國小 / 青少年相關賽事篩選關鍵字
ELEMENTARY_KEYWORDS = (
    "國小", "兒童", "學童", "親子", "分齡", "中小學", "青少年",
    "群岳", "清晨", "華江", "生麗", "摩曼頓", "亞柏", "中正盃",
    "市長盃", "縣長盃", "議長盃", "主委盃", "全國", "城市盃",
    "航空城", "清羽盃", "羽霸", "竹塹", "梅好", "星動", "未來里",
)

# 鐵則 #2：禁止當作賽事專屬連結的通用首頁
GENERIC_HOMEPAGES = {
    "https://mylivescore.tw",
    "https://mylivescore.tw/",
    "https://mylivescore.tw/matches.html",
    "https://lapgo.com.tw",
    "https://lapgo.com.tw/",
    "https://lapgo.com.tw/activity",
    "https://www.racego.app",
    "https://www.racego.app/",
    "https://www.racego.app/races",
    "http://www.bsaila.com.tw",
    "http://www.bsaila.com.tw/cups/list.aspx",
    "https://www.ctb.org.tw",
    "https://www.ctb.org.tw/",
    "https://www.facebook.com",
    "https://www.facebook.com/",
}


def is_camp_or_non_match(title: str) -> bool:
  return any(kw in title for kw in EXCLUDED_CAMP_KEYWORDS)


def is_elementary_relevant(title: str) -> bool:
  if is_camp_or_non_match(title):
    return False
  if any(kw in title for kw in EXCLUDED_NON_ELEMENTARY_KEYWORDS):
    return False
  return any(kw in title for kw in ELEMENTARY_KEYWORDS)


def make_opener() -> urllib.request.OpenerDirector:
  cj = http.cookiejar.CookieJar()
  opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
  opener.addheaders = [
      ("User-Agent", CHROME_UA),
      ("Accept-Language", "zh-TW,zh;q=0.9,en;q=0.8"),
  ]
  return opener


def load_index_html(index_path: str | None) -> str:
  if index_path and os.path.exists(index_path):
    with open(index_path, "r", encoding="utf-8") as f:
      return f.read()
  if index_path and index_path.startswith(("http://", "https://")):
    req = urllib.request.Request(index_path, headers={"User-Agent": CHROME_UA})
    return urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
  req = urllib.request.Request(DEFAULT_INDEX_URL, headers={"User-Agent": CHROME_UA})
  return urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")


def extract_js_events(index_html: str) -> list[dict[str, Any]]:
  """從 index.html 的 INITIAL_EVENTS 擷取結構化賽事物件（無需 Node.js）。"""
  m = re.search(r"(?:const|let|var)\s+INITIAL_EVENTS\s*=\s*\[", index_html)
  if not m:
    raise ValueError("在 index.html 找不到 INITIAL_EVENTS 陣列")

  # 找出對應的結尾 '];'
  start_idx = m.end() - 1
  depth = 0
  in_str: str | None = None
  esc = False
  end_idx = -1
  i = start_idx
  n = len(index_html)
  while i < n:
    ch = index_html[i]
    if in_str:
      if esc:
        esc = False
      elif ch == "\\":
        esc = True
      elif ch == in_str:
        in_str = None
    else:
      if ch in ('"', "'", "`"):
        in_str = ch
      elif ch == "/" and i + 1 < n and index_html[i + 1] == "/":
        nl = index_html.find("\n", i)
        i = n if nl == -1 else nl
        continue
      elif ch == "/" and i + 1 < n and index_html[i + 1] == "*":
        end_c = index_html.find("*/", i + 2)
        i = n if end_c == -1 else end_c + 2
        continue
      elif ch == "[":
        depth += 1
      elif ch == "]":
        depth -= 1
        if depth == 0:
          end_idx = i + 1
          break
    i += 1

  if end_idx == -1:
    raise ValueError("INITIAL_EVENTS 陣列括號未正確閉合")

  raw_js = index_html[start_idx:end_idx]

  # 將 JS 物件語法安全轉為 JSON（去除單行註解、替換未加引號 key、去除尾隨逗號）
  # 逐字解析避免破壞字串中的 // (例如 https://)
  out = []
  in_str = None
  esc = False
  i = 0
  m_len = len(raw_js)
  while i < m_len:
    ch = raw_js[i]
    if in_str:
      out.append(ch)
      if esc:
        esc = False
      elif ch == "\\":
        esc = True
      elif ch == in_str:
        in_str = None
      i += 1
    else:
      if ch in ('"', "'"):
        in_str = ch
        out.append('"')
        i += 1
      elif ch == "/" and i + 1 < m_len and raw_js[i + 1] == "/":
        nl = raw_js.find("\n", i)
        i = m_len if nl == -1 else nl
      elif ch == "/" and i + 1 < m_len and raw_js[i + 1] == "*":
        ec = raw_js.find("*/", i + 2)
        i = m_len if ec == -1 else ec + 2
      else:
        out.append(ch)
        i += 1

  cleaned = "".join(out)
  # 加上物件鍵引號 (位於 { 或 , 後方的 identifier:)
  cleaned = re.sub(r'([{\[,]\s*)([A-Za-z_$][A-Za-z0-9_$]*)(\s*:)', r'\1"\2"\3', cleaned)
  # 去除尾隨逗號
  cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
  return json.loads(cleaned)


def extract_opid(ev: dict[str, Any]) -> str | None:
  for key in ("url", "docUrl", "scheduleUrl", "platform"):
    val = str(ev.get(key) or "")
    m = re.search(r"opid=(\d+)", val, flags=re.I)
    if m:
      return m.group(1)
  return None


def extract_lapgo_slug(ev: dict[str, Any]) -> str | None:
  for key in ("url", "docUrl", "scheduleUrl"):
    val = str(ev.get(key) or "")
    m = re.search(r"lapgo\.com\.tw/web/([A-Za-z0-9_-]+)", val)
    if m:
      return m.group(1)
  return None


# ============================================================================
# 1. 公開平台巡檢模組 (嚴守合規紅線：僅存取公開免登入端點，不繞過 Cloudflare/FB)
# ============================================================================

def patrol_mylivescore(opener: urllib.request.OpenerDirector, tracked_opids: dict[str, dict[str, Any]]) -> dict[str, Any]:
  result: dict[str, Any] = {"new_candidates": [], "tracked_updates": [], "errors": []}
  hdr = {
      "User-Agent": CHROME_UA,
      "Origin": "https://mylivescore.tw",
      "Referer": "https://mylivescore.tw/matches.html",
      "Content-Type": "text/plain;charset=UTF-8",
  }
  try:
    tok_raw = opener.open(
        urllib.request.Request(
            "https://mylivescore.tw/proxytoc.php",
            data=json.dumps({"Account": "officialc", "api": "gtoken"}).encode(),
            headers=hdr,
        ),
        timeout=12,
    ).read().decode("utf-8", "ignore")
    token = json.loads(tok_raw).get("result", "")

    today_str = dt.date.today().isoformat()
    seen_opids: set[str] = set()
    for m_status in ("1", "2"):  # 1=報名中, 2=即將開賽/待開賽
      for year in (str(dt.date.today().year), str(dt.date.today().year + 1)):
        payload = {
            "M_Type": "0",
            "M_Status": m_status,
            "M_Area": "0",
            "Year": year,
            "Month": "",
            "SContent": "",
            "api": "mlist",
            "token": token,
        }
        raw = opener.open(
            urllib.request.Request(
                "https://mylivescore.tw/proxytoc.php",
                data=json.dumps(payload).encode(),
                headers=hdr,
            ),
            timeout=12,
        ).read().decode("utf-8", "ignore")
        parsed = json.loads(raw.replace("\n", "\\n").replace("\r", "\\r"))
        infos = parsed.get("result", {}).get("info", [])
        if not isinstance(infos, list):
          continue
        for item in infos:
          opid = str(item.get("OpenID") or "")
          title = str(item.get("MName") or "").strip()
          match_end = str(item.get("Matchdate2") or item.get("Matchdate1") or "")
          if not opid or opid in seen_opids:
            continue
          seen_opids.add(opid)
          if match_end and match_end < today_str:
            continue
          if opid not in tracked_opids and is_elementary_relevant(title):
            result["new_candidates"].append({
                "platform": "MY Livescore",
                "opid": opid,
                "title": title,
                "regStart": item.get("Registdate1", ""),
                "regEnd": item.get("Registdate2", ""),
                "matchStart": item.get("Matchdate1", ""),
                "matchEnd": item.get("Matchdate2", ""),
                "venue": item.get("Venus", ""),
                "url": f"https://go.mylivescore.link/?opid={opid}",
                "status_code": item.get("M_Status", ""),
            })
  except Exception as e:
    result["errors"].append(f"MY Livescore 總表查詢失敗: {e}")

  # 逐一檢查已追蹤之 opid 即時狀態、賽期異動與最新官方附件 (PDF)
  link_hdr = {
      "User-Agent": CHROME_UA,
      "Content-Type": "application/json",
      "Origin": "https://go.mylivescore.link",
  }
  today_str = dt.date.today().isoformat()
  for opid, ev in tracked_opids.items():
    if str(ev.get("matchEnd") or "") < today_str:
      continue
    try:
      h = {**link_hdr, "Referer": f"https://go.mylivescore.link/?opid={opid}"}
      mi_raw = opener.open(
          urllib.request.Request(
              "https://go.mylivescore.link/api/links.php",
              data=json.dumps({"OpenID": opid, "api": "matchinfo"}).encode(),
              headers=h,
          ),
          timeout=10,
      ).read().decode("utf-8", "ignore")
      mi = json.loads(mi_raw.replace("\n", "\\n").replace("\r", "\\r")).get("linkinfo", {})

      news_raw = opener.open(
          urllib.request.Request(
              "https://go.mylivescore.link/api/links.php",
              data=json.dumps({"OpenID": opid, "api": "news"}).encode(),
              headers=h,
          ),
          timeout=10,
      ).read().decode("utf-8", "ignore")
      news_list = json.loads(news_raw.replace("\n", "\\n").replace("\r", "\\r")).get("result", {}).get("info", [])
      if not isinstance(news_list, list):
        news_list = []

      alerts = []
      live_start = mi.get("start", "")
      live_end = mi.get("end", "")
      if live_start and (live_start != ev.get("matchStart") or live_end != ev.get("matchEnd")):
        alerts.append(
            f"📅 比賽日期異動！系統原記 `{ev.get('matchStart')}~{ev.get('matchEnd')}`，"
            f"官網最新為 `{live_start}~{live_end}`"
        )

      # 鐵則 #4：即時截標偵測
      signup_open = bool(mi.get("signup"))
      if not signup_open and str(ev.get("regEnd") or "") >= today_str and not ev.get("regClosedEarly"):
        alerts.append(
            f"⛔ 疑似提前額滿/關閉報名！原訂截止 `{ev.get('regEnd')}`，但官網 `signup` 已關閉 (M_status={mi.get('M_status')})"
        )

      # 偵測正式賽程 / 籤表 / 報名結果 PDF
      pdf_attachments = []
      for n_item in news_list[:6]:
        link = str(n_item.get("Link") or "")
        cont = str(n_item.get("Cont") or "")
        stime = str(n_item.get("Stime") or "")
        if link or any(k in cont for k in ("賽程", "籤表", "報名結果", "名單", "延期", "調整", "額滿", "截止")):
          pdf_attachments.append({"date": stime, "title": cont, "link": link})
      if mi.get("matches") or mi.get("score"):
        alerts.append(
            f"📋 官網已開啟賽程/即時比分連結！matches={mi.get('matches')} score={mi.get('score')}"
        )

      if alerts or pdf_attachments:
        result["tracked_updates"].append({
            "id": ev.get("id"),
            "title": ev.get("title"),
            "opid": opid,
            "url": f"https://go.mylivescore.link/?opid={opid}",
            "hasSchedule_in_index": ev.get("hasSchedule"),
            "alerts": alerts,
            "recent_news_and_pdfs": pdf_attachments,
        })
    except Exception as e:
      result["errors"].append(f"MY Livescore opid={opid} ({ev.get('id')}) 查詢失敗: {e}")

  return result


def patrol_lapgo(opener: urllib.request.OpenerDirector, tracked_slugs: dict[str, dict[str, Any]]) -> dict[str, Any]:
  result: dict[str, Any] = {"new_candidates": [], "tracked_updates": [], "errors": []}
  try:
    act_html = opener.open(
        urllib.request.Request("https://lapgo.com.tw/activity", headers={"User-Agent": CHROME_UA}),
        timeout=12,
    ).read().decode("utf-8", "ignore")
    m_csrf = re.search(r'name="csrf-token" content="([^"]+)"', act_html)
    if not m_csrf:
      raise ValueError("無法取得 LAPGO CSRF Token")
    csrf = m_csrf.group(1)

    raw = opener.open(
        urllib.request.Request(
            "https://lapgo.com.tw/getCompetitionByDate",
            data=b"",
            headers={
                "User-Agent": CHROME_UA,
                "X-CSRF-TOKEN": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://lapgo.com.tw/activity",
            },
        ),
        timeout=12,
    ).read().decode("utf-8", "ignore")
    data = json.loads(raw)
    unfinished = data.get("unfinished", {})

    today_str = dt.date.today().isoformat()
    for _, items in unfinished.items():
      for item in items:
        if item.get("type") != "羽球比賽":
          continue
        name = str(item.get("name") or "")
        url = str(item.get("url") or "")
        slug_m = re.search(r"/web/([A-Za-z0-9_-]+)", url)
        slug = slug_m.group(1) if slug_m else ""
        if is_camp_or_non_match(name):
          continue

        reg_start = str(item.get("registration_start_date") or "")[:10]
        reg_end = str(item.get("registration_end_date") or "")[:10]
        closed_early = item.get("hide_signup_date") == 1 or bool(item.get("replace_signup_date_text"))

        if slug and slug in tracked_slugs:
          ev = tracked_slugs[slug]
          alerts = []
          if closed_early and reg_end >= today_str and not ev.get("regClosedEarly"):
            alerts.append(
                f"⛔ 報名提前關閉/變更！replace_text={item.get('replace_signup_date_text')}"
            )
          # 用 searchSession 檢查「義學」賽程是否已公開
          yixue_hits = check_lapgo_yixue(opener, url, item.get("id"))
          if yixue_hits:
            alerts.append(f"🏸 LAPGO 官方賽程查到 {len(yixue_hits)} 筆『義學』出賽場次！")
          if alerts:
            result["tracked_updates"].append({
                "id": ev.get("id"),
                "title": ev.get("title"),
                "slug": slug,
                "url": url,
                "alerts": alerts,
                "yixue_sample": yixue_hits[:10],
            })
        elif is_elementary_relevant(name):
          result["new_candidates"].append({
              "platform": "LAPGO",
              "cid": item.get("id"),
              "title": name,
              "regStart": reg_start,
              "regEnd": reg_end,
              "matchStart": item.get("start_date", ""),
              "matchEnd": item.get("end_date", ""),
              "venue": item.get("place_name", ""),
              "url": url,
              "closed_early": closed_early,
          })
  except Exception as e:
    result["errors"].append(f"LAPGO 巡檢失敗: {e}")

  return result


def check_lapgo_yixue(opener: urllib.request.OpenerDirector, comp_url: str, cid: Any) -> list[dict[str, Any]]:
  try:
    page = opener.open(
        urllib.request.Request(comp_url, headers={"User-Agent": CHROME_UA}),
        timeout=10,
    ).read().decode("utf-8", "ignore")
    m_csrf = re.search(r'name="csrf-token" content="([^"]+)"', page)
    if not m_csrf:
      return []
    csrf = m_csrf.group(1)
    if not cid:
      m_cid = re.search(r'id="competition_id"[^>]*value="(\d+)"', page)
      cid = m_cid.group(1) if m_cid else ""
    if not cid:
      return []
    payload = urllib.parse.urlencode({
        "cid": str(cid),
        "date": "",
        "realtime": "",
        "group": "",
        "keyword": "義學",
    }).encode("utf-8")
    raw = opener.open(
        urllib.request.Request(
            "https://lapgo.com.tw/web/searchSession",
            data=payload,
            headers={
                "User-Agent": CHROME_UA,
                "X-CSRF-TOKEN": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": comp_url,
            },
        ),
        timeout=10,
    ).read().decode("utf-8", "ignore")
    parsed = json.loads(raw)
    if isinstance(parsed, list):
      return parsed
    if isinstance(parsed, dict):
      for v in parsed.values():
        if isinstance(v, list) and v:
          return v
  except Exception:
    return []
  return []


def patrol_bsaila(opener: urllib.request.OpenerDirector, tracked_urls: set[str]) -> dict[str, Any]:
  result: dict[str, Any] = {"new_candidates": [], "errors": []}
  try:
    raw = opener.open(
        urllib.request.Request("http://www.bsaila.com.tw/cups/list.aspx?cid=6", headers={"User-Agent": CHROME_UA}),
        timeout=12,
    ).read().decode("utf-8", "ignore")
    seen = set()
    for href, title_html in re.findall(
        r'href=["\'](/cup/index\.aspx\?bsid=\d+)["\'][^>]*>(.*?)</a>', raw, flags=re.S
    ):
      full_url = f"http://www.bsaila.com.tw{href}"
      title = html.unescape(re.sub(r"<[^>]+>", "", title_html)).strip()
      if not title or full_url in seen or full_url in tracked_urls:
        continue
      seen.add(full_url)
      if is_elementary_relevant(title):
        result["new_candidates"].append({
            "platform": "盃賽網 Bsaila",
            "title": title,
            "url": full_url,
        })
  except Exception as e:
    result["errors"].append(f"Bsaila 巡檢失敗: {e}")
  return result


# ============================================================================
# 2. 官方賽程 / 名單 PDF 快速解析器 (取代人工翻頁與截圖 OCR)
# ============================================================================

def extract_pdf_pages(pdf_path: str) -> list[str]:
  # 優先使用 pypdf / pdfplumber，若無則降級呼叫系統 pdftotext
  try:
    import pypdf  # type: ignore
    reader = pypdf.PdfReader(pdf_path)
    return [(p.extract_text() or "") for p in reader.pages]
  except ImportError:
    pass

  try:
    import pdfplumber  # type: ignore
    with pdfplumber.open(pdf_path) as pdf:
      return [(p.extract_text() or "") for p in pdf.pages]
  except ImportError:
    pass

  if shutil.which("pdftotext"):
    proc = subprocess.run(
        ["pdftotext", "-layout", pdf_path, "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.split("\x0c")

  raise RuntimeError(
      "找不到 PDF 解析工具！請安裝 `pip install pypdf` 或系統套件 `poppler-utils` (pdftotext)。"
  )


def cmd_scan_pdf(source: str, keyword: str) -> int:
  tmp_file: str | None = None
  pdf_path = source
  try:
    if source.startswith(("http://", "https://")):
      parts = urllib.parse.urlsplit(source)
      safe_url = urllib.parse.urlunsplit((
          parts.scheme,
          parts.netloc,
          urllib.parse.quote(urllib.parse.unquote(parts.path), safe="/:@()_-."),
          parts.query,
          parts.fragment,
      ))
      req = urllib.request.Request(safe_url, headers={"User-Agent": CHROME_UA})
      data = urllib.request.urlopen(req, timeout=20).read()
      fd, tmp_file = tempfile.mkstemp(suffix=".pdf")
      os.close(fd)
      with open(tmp_file, "wb") as f:
        f.write(data)
      pdf_path = tmp_file

    if not os.path.exists(pdf_path):
      print(f"❌ 找不到 PDF 檔案：{pdf_path}", file=sys.stderr)
      return 1

    pages = extract_pdf_pages(pdf_path)
    keywords = [k.strip() for k in keyword.split(",") if k.strip()]
    hits = []
    for pno, text in enumerate(pages, start=1):
      lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
      page_header = " | ".join(lines[:3])[:120] if lines else ""
      for idx, ln in enumerate(lines):
        compact_ln = re.sub(r"\s+", "", ln)
        matched_kws = [kw for kw in keywords if kw in ln or kw in compact_ln]
        if matched_kws:
          ctx = lines[max(0, idx - 1): min(len(lines), idx + 2)]
          hits.append({
              "page": pno,
              "header": page_header,
              "matched": matched_kws,
              "match_line": ln,
              "context": ctx,
          })

    print(f"# 📄 官方 PDF 名單掃描結果（關鍵字：`{keyword}`）")
    print(f"- **來源**：`{source}`")
    print(f"- **總頁數**：{len(pages)} 頁 ｜ **命中筆數**：{len(hits)} 筆")
    print("> ⚠️ **鐵則 #1 提醒**：僅限「官方正式賽程表 / 籤表 / 秩序冊」始可寫入 `yixueEntries`；若僅為「報名結果/未抽籤名單」，請核對後視規程決定是否待賽程表再解鎖。\n")

    if not hits:
      print(f"（未在文字層找到 `{keyword}`。若此 PDF 為純掃描圖片檔，請改用個人反重力直接讀取 PDF 視覺頁次。）")
    else:
      for h in hits:
        print(f"- **第 {h['page']} 頁** (`{h['header']}`)")
        print(f"  - 命中：`{h['match_line']}`")
    return 0
  finally:
    if tmp_file and os.path.exists(tmp_file):
      os.remove(tmp_file)


# ============================================================================
# 3. 三大防呆鐵則審計器 (validate)
# ============================================================================

def cmd_validate(index_path: str | None) -> int:
  html_text = load_index_html(index_path)
  events = extract_js_events(html_text)
  issues: list[str] = []

  for ev in events:
    eid = ev.get("id", "?")
    title = ev.get("title", "")
    url = str(ev.get("url") or "").strip()
    has_sched = bool(ev.get("hasSchedule"))
    entries = ev.get("yixueEntries") or []

    # 鐵則 #1：沒有官方正式賽程表不得填寫人名（隊伍層級除外）
    if not has_sched and entries:
      issues.append(f"[鐵則#1 違規] {eid} 《{title}》 hasSchedule=false 卻填有 {len(entries)} 筆 yixueEntries！")

    # 鐵則 #2：禁止通用首頁
    if url in GENERIC_HOMEPAGES:
      issues.append(f"[鐵則#2 違規] {eid} 《{title}》 使用了通用首頁 URL：{url}")

    # 鐵則 #3：排除非正式比賽營隊
    if is_camp_or_non_match(title):
      issues.append(f"[鐵則#3 違規] {eid} 《{title}》 疑似非比賽營隊/培訓班")

    # 日期邏輯檢查
    rs, re_d = str(ev.get("regStart") or ""), str(ev.get("regEnd") or "")
    ms, me = str(ev.get("matchStart") or ""), str(ev.get("matchEnd") or "")
    if rs and re_d and rs > re_d:
      issues.append(f"[日期錯誤] {eid} regStart({rs}) > regEnd({re_d})")
    if ms and me and ms > me:
      issues.append(f"[日期錯誤] {eid} matchStart({ms}) > matchEnd({me})")

  print(f"✅ 已掃描 {len(events)} 場賽事（來源：{index_path or 'GitHub main/index.html'}）")
  if not issues:
    print("🎉 100% 通過三大資料防呆鐵則與日期檢核，零違規！")
    return 0
  print(f"⚠️ 發現 {len(issues)} 項需修正項目：")
  for it in issues:
    print(f"  - {it}")
  return 2


# ============================================================================
# 4. 主巡檢命令 (patrol)
# ============================================================================

def cmd_patrol(index_path: str | None, out_path: str | None) -> int:
  html_text = load_index_html(index_path)
  events = extract_js_events(html_text)
  opener = make_opener()

  tracked_opids: dict[str, dict[str, Any]] = {}
  tracked_slugs: dict[str, dict[str, Any]] = {}
  tracked_urls: set[str] = set()
  manual_queue: list[dict[str, Any]] = []
  today_str = dt.date.today().isoformat()

  for ev in events:
    for k in ("url", "docUrl", "scheduleUrl"):
      if ev.get(k):
        tracked_urls.add(str(ev[k]).strip())
    opid = extract_opid(ev)
    if opid:
      tracked_opids[opid] = ev
    slug = extract_lapgo_slug(ev)
    if slug:
      tracked_slugs[slug] = ev

    # 整理需人工透過自己瀏覽器檢查的 Cloudflare / FB 項目（合規紅線：絕不繞過）
    url_str = str(ev.get("url") or "")
    if str(ev.get("matchEnd") or "") >= today_str or (
        not ev.get("hasSchedule") and "未報" not in str(ev.get("yixueStatus") or "")
    ):
      if "racego.app" in url_str:
        manual_queue.append({
            "id": ev.get("id"),
            "title": ev.get("title"),
            "reason": "RaceGo (Cloudflare 防護，請以本人瀏覽器開啟並點書籤/下載 PDF)",
            "url": url_str,
        })
      elif "facebook.com" in url_str:
        manual_queue.append({
            "id": ev.get("id"),
            "title": ev.get("title"),
            "reason": "Facebook 需本人登入查看貼文（請用書籤一鍵擷取純文字＋連結）",
            "url": url_str,
        })

  ml_res = patrol_mylivescore(opener, tracked_opids)
  lap_res = patrol_lapgo(opener, tracked_slugs)
  bs_res = patrol_bsaila(opener, tracked_urls)

  lines: list[str] = []
  lines.append(f"# 🛰️ 國小羽球賽事自動巡檢報告 ({dt.datetime.now().strftime('%Y-%m-%d %H:%M')})")
  lines.append(f"- 追蹤基準：`{index_path or 'GitHub main/index.html'}`（共 {len(events)} 場）")
  lines.append(f"- 已自動巡檢公開平台：MY Livescore（比對 {len(tracked_opids)} 場 opid）、LAPGO（比對 {len(tracked_slugs)} 場 slug）、盃賽網 Bsaila\n")

  lines.append("## 🚨 一、已追蹤賽事即時異動（提前截止 / 賽期調整 / 新公告 PDF）")
  updates = ml_res["tracked_updates"] + lap_res["tracked_updates"]
  if not updates:
    lines.append("- 目前無即時異動。")
  else:
    for u in updates:
      lines.append(f"### • `{u['id']}` {u['title']}")
      lines.append(f"  - 專屬頁：{u['url']}")
      for al in u.get("alerts", []):
        lines.append(f"  - {al}")
      for pdf in u.get("recent_news_and_pdfs", []):
        link_str = f" ➔ {pdf['link']}" if pdf.get("link") else ""
        lines.append(f"  - [{pdf['date']}] {pdf['title']}{link_str}")
      if u.get("yixue_sample"):
        lines.append(f"  - LAPGO 義學賽程節錄：`{json.dumps(u['yixue_sample'][:3], ensure_ascii=False)}`")

  lines.append("\n## 🆕 二、新發現之國小相關公開賽事候選（已自動排除訓練營）")
  new_cands = ml_res["new_candidates"] + lap_res["new_candidates"] + bs_res["new_candidates"]
  if not new_cands:
    lines.append("- 本次未發現尚未收錄之公開新賽事。")
  else:
    for c in new_cands[:30]:
      dates = f"報名 `{c.get('regStart','')}~{c.get('regEnd','')}` ｜ 比賽 `{c.get('matchStart','')}~{c.get('matchEnd','')}`" if c.get("matchStart") else ""
      lines.append(f"- **[{c['platform']}]** {c['title']} {dates}")
      lines.append(f"  - 專屬連結：{c['url']} ｜ 地點：{c.get('venue', '待查')}")

  lines.append("\n## 🧭 三、合規人工瀏覽器待檢佇列（RaceGo Cloudflare / FB 登入牆 — 嚴禁自動繞過）")
  lines.append("> 💡 請在個人已登入之 Chrome 開啟下列頁面，點擊「🏸 一鍵擷取書籤」複製文字，或將下載之 PDF 交由 `scan-pdf` 解析：")
  if not manual_queue:
    lines.append("- 目前無進行中之 RaceGo/FB 待檢項目。")
  else:
    for mq in manual_queue:
      lines.append(f"- `{mq['id']}` {mq['title']} — {mq['reason']}\n  - {mq['url']}")
  lines.append("- 固定社團巡檢：FB《全台羽球交流賽》、《全國青少年國小羽球資訊交流》、競賽咖總表 https://www.racego.app/races")

  all_errs = ml_res["errors"] + lap_res["errors"] + bs_res["errors"]
  if all_errs:
    lines.append("\n## ⚠️ 四、巡檢錯誤紀錄")
    for e in all_errs:
      lines.append(f"- {e}")

  report = "\n".join(lines) + "\n"
  if out_path:
    with open(out_path, "w", encoding="utf-8") as f:
      f.write(report)
    print(f"✅ 巡檢報告已寫入：{out_path}")
  print(report)
  return 0


# ============================================================================
# 5. Chrome 一鍵擷取書籤工具 (免截圖、免 OCR、100% 抓真實連結)
# ============================================================================

BOOKMARKLET_CODE = (
    "javascript:(function(){"
    "var u=location.href,t=document.title;"
    "var sel=window.getSelection?window.getSelection().toString().trim():'';"
    "var txt=sel||document.body.innerText.slice(0,8000);"
    "var links=Array.from(document.querySelectorAll('a[href]')).map(function(a){"
    "return (a.innerText.trim().slice(0,40)||'連結')+' => '+a.href;"
    "}).filter(function(s){"
    "return /pdf|drive\\.google|forms\\.gle|mylivescore|lapgo|racego|bsaila|beclass|ctb\\.org/i.test(s);"
    "}).slice(0,30);"
    "var out='【🏸 羽球賽事擷取】\\n頁面標題：'+t+'\\n來源網址：'+u+'\\n\\n--- 相關連結 ---\\n'"
    "+(links.length?links.join('\\n'):'(無)')+'\\n\\n--- 頁面文字 ---\\n'+txt;"
    "navigator.clipboard.writeText(out).then(function(){"
    "alert('✅ 已擷取文字與 '+links.length+' 個相關連結到剪貼簿！直接貼給個人反重力即可更新網站。');"
    "}).catch(function(){prompt('請按 Ctrl+C 複製以下擷取內容：',out);});"
    "})();"
)


def main() -> int:
  parser = argparse.ArgumentParser(description="tw-badminton-tracker Personal Antigravity Tool")
  sub = parser.add_subparsers(dest="cmd", required=True)

  p_patrol = sub.add_parser("patrol", help="自動巡檢公開羽球平台並產出差異報告")
  p_patrol.add_argument("--index", default=None, help="本機 index.html 路徑（省略則讀取 GitHub 最新版）")
  p_patrol.add_argument("--out", default=None, help="將 Markdown 報告另存為檔案")

  p_pdf = sub.add_parser("scan-pdf", help="解析本機或公開 PDF 並篩出關鍵字（預設：義學）")
  p_pdf.add_argument("source", help="本機 PDF 路徑或公開 PDF URL")
  p_pdf.add_argument("--keyword", default="義學", help="要搜尋的學校或選手關鍵字")

  p_val = sub.add_parser("validate", help="以三大防呆鐵則審計 index.html")
  p_val.add_argument("--index", default=None, help="本機 index.html 路徑")

  sub.add_parser("bookmarklet", help="輸出 Chrome 一鍵擷取書籤碼（專治 FB/RaceGo 免截圖）")

  args = parser.parse_args()
  if args.cmd == "patrol":
    return cmd_patrol(args.index, args.out)
  if args.cmd == "scan-pdf":
    return cmd_scan_pdf(args.source, args.keyword)
  if args.cmd == "validate":
    return cmd_validate(args.index)
  if args.cmd == "bookmarklet":
    print("將以下整行貼到 Chrome 新增書籤的「網址 (URL)」欄位即可一鍵使用：\n")
    print(BOOKMARKLET_CODE)
    return 0
  return 1


if __name__ == "__main__":
  sys.exit(main())
