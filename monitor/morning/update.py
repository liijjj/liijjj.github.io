#!/usr/bin/env python3
"""每天早间检查衢州 AQI 与可转债申购，满足条件时合并成一条钉钉消息。

- 触发时间由 workflow 的 cron 决定（北京时间 07:33）；
- 衢州 AQI 来自 WAQI（与天气页同源），取 data.aqi，严格大于 130 才提醒，
  内容形如 1230衢aqi🔴152（月日 + 城市 + aqi + 等级颜色 emoji + 数值）；
- 当天有可转债申购时提醒 1230三有债（月日 + 周几 + 有债）；
- 两项都有时合并推送一条（可转债在前），标题共用开头的日期：
  1230三有债、衢aqi🔴152；正文两行各带日期。都没有时不推送；
- 正文末尾的 U 是钉钉机器人的关键词，不能删；
- 某个数据源失败时，另一项照常推送，最后以非零退出码标红任务。
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
USER_AGENT = "liijjj-morning/1.0 (+https://github.com/liijjj/liijjj.github.io)"
TIMEOUT = 20
RETRIES = 3

WEEKDAY_CHARS = ["一", "二", "三", "四", "五", "六", "日"]
KZZ_API = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# AQI 等级颜色 emoji，和天气页 AQI 数字的颜色（site.css 的 .aqi-c1 ~ .aqi-c6）一致
AQI_LEVELS = [
    (50, "🟢"),  # 优
    (100, "🟡"),  # 良
    (150, "🟠"),  # 轻度污染
    (200, "🔴"),  # 中度污染
    (300, "🟣"),  # 重度污染
    (float("inf"), "🟤"),  # 严重污染
]

# WAQI 的衢州监测站，与天气页 fetch_data.py 保持一致
WAQI_CITY = "quzhou"
AQI_THRESHOLD = 130
# 页面瓦片使用的公开 token，同时也是可用的 WAQI API token。
# 仓库 Secrets 里配置了 AQICN_TOKEN 时优先使用 Secrets。
FALLBACK_AQICN_TOKEN = "fcb33ba925bd1ca319369d0eb68a0170054b7b05"


def fetch_json(url: str) -> dict:
    last_error: Exception | None = None
    for attempt in range(1, RETRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.load(response)
        except Exception as exc:  # noqa: BLE001 - 重试后统一抛出
            last_error = exc
            if attempt < RETRIES:
                time.sleep(attempt * 2)
    raise RuntimeError(str(last_error))


def fetch_kzz(day: str) -> list[dict]:
    params = {
        "reportName": "RPT_BOND_CB_LIST",
        "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,CORRECODE,PUBLIC_START_DATE",
        "filter": f"(PUBLIC_START_DATE='{day}')",
        "pageNumber": "1",
        "pageSize": "50",
        "source": "WEB",
        "client": "WEB",
    }
    url = f"{KZZ_API}?{urllib.parse.urlencode(params)}"
    payload = fetch_json(url)

    # 9201 表示当天没有数据；其他错误直接抛出来，让任务变红
    if payload.get("code") == 9201:
        return []
    if payload.get("code") != 0:
        raise RuntimeError(payload.get("message") or f"接口返回 {payload.get('code')}")

    return (payload.get("result") or {}).get("data") or []


def fetch_aqi() -> int | float:
    token = os.environ.get("AQICN_TOKEN", "").strip() or FALLBACK_AQICN_TOKEN
    url = f"https://api.waqi.info/feed/{WAQI_CITY}/?token={urllib.parse.quote(token)}"
    payload = fetch_json(url)
    if payload.get("status") != "ok":
        detail = json.dumps(payload, ensure_ascii=False)[:200]
        raise RuntimeError(f"WAQI 返回异常：{detail}")

    data = payload.get("data")
    raw = data.get("aqi") if isinstance(data, dict) else None
    if raw is None or isinstance(raw, bool):
        raise RuntimeError("WAQI 没有返回 AQI 数值")
    try:
        aqi = float(raw)
    except (TypeError, ValueError):
        raise RuntimeError(f"WAQI 返回的 AQI 不是数字：{raw!r}") from None
    if not math.isfinite(aqi):
        raise RuntimeError(f"WAQI 返回的 AQI 不是有效数字：{raw!r}")
    return int(aqi) if aqi.is_integer() else aqi


def aqi_emoji(aqi: int | float) -> str:
    for limit, emoji in AQI_LEVELS:
        if aqi <= limit:
            return emoji
    return AQI_LEVELS[-1][1]


def aqi_color_text(aqi: int | float) -> str:
    """例如 衢aqi🔴152。"""
    return f"衢aqi{aqi_emoji(aqi)}{aqi}"


def format_aqi(aqi: int | float, now: datetime) -> str:
    """例如 1230衢aqi🔴152。"""
    return f"{now:%m%d}{aqi_color_text(aqi)}"


def format_kzz(now: datetime) -> str:
    """例如 1230三有债，三表示周三。"""
    return f"{now:%m%d}{WEEKDAY_CHARS[now.weekday()]}有债"


def build_message(now: datetime, kzz: bool, aqi: int | float | None) -> tuple[str, str] | None:
    """拼出钉钉 markdown 消息的 (title, text)；没有任何内容时返回 None。

    两项并列时标题共用开头的日期，正文每行各带日期：
        标题：1230三有债、衢aqi🔴152
        正文：1230三有债
             1230衢aqi🔴152U
    """
    lines = []
    title_parts = []
    if kzz:
        lines.append(format_kzz(now))
        title_parts.append(format_kzz(now))
    if aqi is not None:
        lines.append(format_aqi(aqi, now))
        title_parts.append(aqi_color_text(aqi) if kzz else format_aqi(aqi, now))
    if not lines:
        return None
    # 正文末尾的 U 是钉钉机器人的关键词，不能删
    return "、".join(title_parts), "\n".join(lines) + "U"


def push(webhook: str, title: str, text: str) -> dict:
    message = {"msgtype": "markdown", "markdown": {"title": title, "text": text}}
    request = urllib.request.Request(
        webhook,
        data=json.dumps(message).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        raw = response.read().decode("utf-8", "replace")
    try:
        result = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"钉钉返回的不是 JSON：{raw[:200]}") from None
    if result.get("errcode") != 0:
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def main() -> int:
    now = datetime.now(CST)
    today = now.strftime("%Y-%m-%d")
    failed = False

    kzz_today = False
    try:
        rows = fetch_kzz(today)
        if rows:
            kzz_today = True
            names = "、".join(
                str(row.get("SECURITY_NAME_ABBR") or row.get("SECURITY_CODE"))
                for row in rows
            )
            print(f"检测到今日可转债申购：{format_kzz(now)}（{names}）")
        else:
            print(f"今日（{today}）没有可转债申购。")
    except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响 AQI 推送
        failed = True
        print(f"可转债接口失败：{exc}", file=sys.stderr)

    aqi_alert: int | float | None = None
    try:
        aqi = fetch_aqi()
        if aqi > AQI_THRESHOLD:
            aqi_alert = aqi
            print(f"衢州 AQI = {aqi}，大于 {AQI_THRESHOLD}，需要提醒：{format_aqi(aqi, now)}")
        else:
            print(f"衢州 AQI = {aqi}，未超过 {AQI_THRESHOLD}，不提醒。")
    except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响可转债推送
        failed = True
        print(f"WAQI 失败：{exc}", file=sys.stderr)

    message = build_message(now, kzz_today, aqi_alert)
    if message is None:
        print("不满足推送条件，不推送钉钉。")
        return 1 if failed else 0

    title, text = message
    webhook = os.environ.get("DINGTALK_WEBHOOK", "").strip()
    if not webhook:
        print("未配置 DINGTALK_WEBHOOK，跳过钉钉推送。")
        return 1 if failed else 0

    try:
        push(webhook, title, text)
    except Exception as exc:  # noqa: BLE001 - 推送失败要让任务变红
        print(f"钉钉推送失败：{exc}", file=sys.stderr)
        return 1

    print(f"钉钉推送成功：{title}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
