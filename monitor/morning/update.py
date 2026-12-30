#!/usr/bin/env python3
"""检查衢州 AQI 与可转债申购，满足条件时推送钉钉。

- 触发时间由 workflow 的 cron 决定（北京时间 07:33 和 15:33）；
- morning 模式：检查当天可转债申购（有新债）+ 衢州 AQI；
- aqi 模式：只检查衢州 AQI（15:33 下午复查用）；
- 衢州 AQI 来自 WAQI（与天气页同源），取 data.aqi，严格大于 120 才提醒；
- 当天已经成功推送过含 AQI 的消息后，后面的检查不再推 AQI
  （只推送了「有新债」不算），日期记在 --state 指定的 JSON 文件里；
- 两项都有时合并推送一条（可转债在前），标题不带关键词 U；
- 正文每行带检查时间（YYYYMMDD周XHH:MM），关键词 U 固定在最后一行行末，不能删；
- 某个数据源失败时，另一项照常推送，最后以非零退出码标红任务。

消息示例（两项都有）：
    标题：1230周三有债、衢气🔴152
    正文：20261230周三07:33有新债
         20261230周三07:34衢州aqi=🔴152U
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
AQI_THRESHOLD = 120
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


def weekday_cn(now: datetime) -> str:
    """例如 周三。"""
    return f"周{WEEKDAY_CHARS[now.weekday()]}"


def aqi_color_text(aqi: int | float) -> str:
    """标题里的 AQI 部分，例如 衢气🔴152。"""
    return f"衢气{aqi_emoji(aqi)}{aqi}"


def format_kzz_title(now: datetime) -> str:
    """标题里的新债部分，例如 1230周三有债。"""
    return f"{now:%m%d}{weekday_cn(now)}有债"


def format_kzz_line(now: datetime) -> str:
    """正文里的新债行（不含关键词 U），例如 20261230周三07:33有新债。"""
    return f"{now:%Y%m%d}{weekday_cn(now)}{now:%H:%M}有新债"


def format_aqi_line(aqi: int | float, now: datetime) -> str:
    """正文里的 AQI 行（不含关键词 U），例如 20261230周三07:34衢州aqi=🔴152。"""
    return (
        f"{now:%Y%m%d}{weekday_cn(now)}{now:%H:%M}"
        f"衢州aqi={aqi_emoji(aqi)}{aqi}"
    )


def build_message(
    kzz_at: datetime | None, aqi: int | float | None, aqi_at: datetime | None
) -> tuple[str, str] | None:
    """拼出钉钉 markdown 消息的 (title, text)；没有任何内容时返回 None。

    标题永远不带关键词 U，正文最后一行的行末固定带 U：
        都有时  标题：1230周三有债、衢气🔴152
                正文：20261230周三07:33有新债
                     20261230周三07:34衢州aqi=🔴152U
        仅 AQI  标题：1230周三衢气🔴152
                正文：20261230周三07:34衢州aqi=🔴152U
        仅新债  标题：1230周三有债
                正文：20261230周三07:33有新债U
    """
    if kzz_at is None and aqi is None:
        return None
    if aqi is not None and aqi_at is None:
        raise ValueError("aqi_at is required when aqi is given")

    title_parts = []
    lines = []
    if kzz_at is not None:
        title_parts.append(format_kzz_title(kzz_at))
        lines.append(format_kzz_line(kzz_at))
    if aqi is not None:
        # 两项并列时标题共用开头的日期：1230周三有债、衢气🔴152
        title_parts.append(
            aqi_color_text(aqi)
            if kzz_at is not None
            else f"{aqi_at:%m%d}{weekday_cn(aqi_at)}{aqi_color_text(aqi)}"
        )
        lines.append(format_aqi_line(aqi, aqi_at))
    title = "、".join(title_parts)
    # 关键词 U 只放在正文最后一行行末，不能删
    text = "\n".join(lines) + "U"
    return title, text


def load_state(path: Path | None) -> dict:
    if path is None or not path.exists():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError) as exc:
        print(f"状态文件读取失败，按空状态处理：{exc}", file=sys.stderr)
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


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
    parser = argparse.ArgumentParser(description="衢州 AQI 与新债的钉钉提醒")
    parser.add_argument(
        "--mode",
        choices=("morning", "aqi"),
        default="morning",
        help="morning：新债 + AQI；aqi：只检查 AQI",
    )
    parser.add_argument(
        "--state",
        default="",
        help="记录当天是否已推送过 AQI 的 JSON 文件",
    )
    args = parser.parse_args()

    now = datetime.now(CST)
    today = now.strftime("%Y-%m-%d")
    state_path = Path(args.state) if args.state else None
    state = load_state(state_path)
    aqi_pushed_today = state.get("aqi_pushed_date") == today
    failed = False

    kzz_at: datetime | None = None
    if args.mode == "morning":
        try:
            rows = fetch_kzz(today)
            if rows:
                kzz_at = datetime.now(CST)
                names = "、".join(
                    str(row.get("SECURITY_NAME_ABBR") or row.get("SECURITY_CODE"))
                    for row in rows
                )
                print(f"检测到今日可转债申购：{names}")
            else:
                print(f"今日（{today}）没有可转债申购。")
        except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响 AQI 推送
            failed = True
            print(f"可转债接口失败：{exc}", file=sys.stderr)
    else:
        print("本次只检查 AQI，不检查可转债。")

    aqi_alert: int | float | None = None
    aqi_at: datetime | None = None
    if aqi_pushed_today:
        print(f"今天（{today}）已经推送过 AQI，本次不再推送 AQI。")
    else:
        try:
            aqi = fetch_aqi()
            aqi_at = datetime.now(CST)
            if aqi > AQI_THRESHOLD:
                aqi_alert = aqi
                print(f"衢州 AQI = {aqi}，大于 {AQI_THRESHOLD}，需要提醒：{format_aqi_line(aqi, aqi_at)}")
            else:
                print(f"衢州 AQI = {aqi}，未超过 {AQI_THRESHOLD}，不提醒。")
        except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响可转债推送
            failed = True
            print(f"WAQI 失败：{exc}", file=sys.stderr)

    message = build_message(kzz_at, aqi_alert, aqi_at)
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
    if aqi_alert is not None and state_path is not None:
        state["aqi_pushed_date"] = today
        save_state(state_path, state)
        print(f"已记录今天（{today}）推送过 AQI。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
