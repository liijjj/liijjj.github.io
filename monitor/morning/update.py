#!/usr/bin/env python3
"""检查衢州 AQI、可转债申购与节前馒头提醒，满足条件时推送钉钉。

- 触发时间由 workflow 的 cron 决定（北京时间 07:33 和 15:33）；
- morning 模式：新债 + 节前馒头提醒（提前 2 天）+ 衢州 AQI；
- aqi 模式：只检查衢州 AQI（15:33 下午复查用）；
- 衢州 AQI 来自 WAQI（与天气页同源），取 data.aqi，严格大于 120 才提醒；
- 当天已经成功推送过含 AQI 的消息后，后面的检查不再推 AQI
  （只推送了「有新债」或「馒头」不算），日期记在 --state 指定的 JSON 文件里；
- 馒头提醒来自 holiday-cn（每天自动抓国务院公告），在放假前 2 天的早上提醒，
  连续合并的假期只提醒一次；当天是否已推送同样记在 state 文件里；
- 标题按「1 新债、2 节日、3 空气」排，以 MMDD周X 开头；
- 正文不同项目各占一行，顺序相同；关键词 U 固定在最后一行行末，不能删；
- 某个数据源失败时，其他项照常推送，最后以非零退出码标红任务。

消息示例（2026-12-30 三项都有时）：
    标题：1230周三有💰、元旦🍞、衢气🔴152
    正文：261230周三07:33有新债
         261230周三07:33元旦馒头，270101周五-270103周日休息
         261230周三07:34衢州aqi🔴152U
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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
USER_AGENT = "liijjj-morning/1.0 (+https://github.com/liijjj/liijjj.github.io)"
TIMEOUT = 20
RETRIES = 3

WEEKDAY_CHARS = ["一", "二", "三", "四", "五", "六", "日"]
KZZ_API = "https://datacenter-web.eastmoney.com/api/data/v1/get"

# holiday-cn：每天自动抓国务院公告的免费节假日数据（MIT），按年一个 JSON
HOLIDAY_URLS = (
    "https://raw.githubusercontent.com/NateScarlet/holiday-cn/master/{year}.json",
    "https://cdn.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
)
# 调休补班日只认假期前后 30 天内的同名上班日，避免混入相邻年份的同名假期
MAKEUP_WINDOW_DAYS = 30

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


def fetch_holiday_year(year: int) -> dict[date, dict]:
    """读取 holiday-cn 某一年的数据；主地址失败时换 jsDelivr。"""
    errors = []
    for template in HOLIDAY_URLS:
        url = template.format(year=year)
        try:
            payload = fetch_json(url)
            raw_days = payload.get("days")
            if not isinstance(raw_days, list):
                raise RuntimeError("返回内容缺少 days")
            days: dict[date, dict] = {}
            for item in raw_days:
                if not isinstance(item, dict) or not isinstance(item.get("date"), str):
                    continue
                try:
                    day = date.fromisoformat(item["date"])
                except ValueError:
                    continue
                days[day] = {
                    "name": str(item.get("name") or ""),
                    "isOffDay": bool(item.get("isOffDay")),
                }
            return days
        except Exception as exc:  # noqa: BLE001 - 换下一个源
            errors.append(f"{url}：{exc}")
    raise RuntimeError("；".join(errors)[:300])


def load_holiday_days(today: date) -> dict[date, dict]:
    """读取当年与次年的节假日数据；次年文件通常 11 月后才发布。"""
    days = fetch_holiday_year(today.year)
    try:
        days.update(fetch_holiday_year(today.year + 1))
    except Exception as exc:  # noqa: BLE001 - 12 月的假期安排可能在下一年的文件里
        if today.month == 12:
            raise RuntimeError(f"holiday-cn {today.year + 1} 获取失败：{exc}") from None
        print(f"次年节假日数据暂不可用（{exc}），不影响判断。", file=sys.stderr)
    return days


def short_holiday_name(name: str) -> str:
    """标题里的节日简称：清明节 -> 清明，国庆节、中秋节 -> 国庆，春节保持 春节。"""
    first = name.split("、")[0].strip()
    if first.endswith("节") and first != "春节":
        first = first[:-1]
    return first


def find_mantou(today: date, days: dict[date, dict]) -> dict | None:
    """今天正好是某个连续假期开始前 2 天时返回假期信息，否则返回 None。

    连续休息（含多个节日合并）从第一天开始算起，只在假期块开始时提醒一次。
    """
    start = today + timedelta(days=2)
    entry = days.get(start)
    if not entry or not entry["isOffDay"]:
        return None
    before = days.get(start - timedelta(days=1))
    if before and before["isOffDay"]:
        return None

    end = start
    names = {entry["name"]}
    while True:
        nxt = days.get(end + timedelta(days=1))
        if not nxt or not nxt["isOffDay"]:
            break
        end += timedelta(days=1)
        names.add(nxt["name"])

    makeup = sorted(
        d
        for d, item in days.items()
        if not item["isOffDay"]
        and item["name"] in names
        and start - timedelta(days=MAKEUP_WINDOW_DAYS) <= d <= end + timedelta(days=MAKEUP_WINDOW_DAYS)
    )
    return {
        "name": entry["name"],
        "short": short_holiday_name(entry["name"]),
        "start": start,
        "end": end,
        "makeup": makeup,
    }


def aqi_emoji(aqi: int | float) -> str:
    for limit, emoji in AQI_LEVELS:
        if aqi <= limit:
            return emoji
    return AQI_LEVELS[-1][1]


def weekday_cn(d: datetime | date) -> str:
    """例如 周三。"""
    return f"周{WEEKDAY_CHARS[d.weekday()]}"


def fmt_short_date(d: date) -> str:
    """例如 270101周五。"""
    return f"{d:%y%m%d}{weekday_cn(d)}"


def aqi_color_text(aqi: int | float) -> str:
    """标题里的 AQI 部分，例如 衢气🔴152。"""
    return f"衢气{aqi_emoji(aqi)}{aqi}"


def format_kzz_line(now: datetime) -> str:
    """正文里的新债行（不含关键词 U），例如 261230周三07:33有新债。"""
    return f"{now:%y%m%d}{weekday_cn(now)}{now:%H:%M}有新债"


def format_aqi_line(aqi: int | float, now: datetime) -> str:
    """正文里的 AQI 行（不含关键词 U），例如 261230周三07:34衢州aqi🔴152。"""
    return (
        f"{now:%y%m%d}{weekday_cn(now)}{now:%H:%M}"
        f"衢州aqi{aqi_emoji(aqi)}{aqi}"
    )


def format_mantou_line(plan: dict, now: datetime) -> str:
    """正文里的馒头行（不含关键词 U），例如：
    270203周三07:33春节馒头，270205周五-270213周六休息，270131周日、270214周日补班
    """
    start, end = plan["start"], plan["end"]
    if start == end:
        rest = f"{fmt_short_date(start)}休息"
    else:
        rest = f"{fmt_short_date(start)}-{fmt_short_date(end)}休息"
    parts = [f"{now:%y%m%d}{weekday_cn(now)}{now:%H:%M}{plan['short']}馒头", rest]
    if plan["makeup"]:
        parts.append("、".join(fmt_short_date(d) for d in plan["makeup"]) + "补班")
    return "，".join(parts)


def build_message(
    now: datetime,
    kzz_at: datetime | None,
    aqi: int | float | None,
    aqi_at: datetime | None,
    mantou: tuple[datetime, dict] | None = None,
) -> tuple[str, str] | None:
    """拼出钉钉 markdown 消息的 (title, text)；没有任何内容时返回 None。

    标题以 MMDD周X 开头，按「1 新债、2 节日、3 空气」排，标题里「债」用 💰、
    「馒头」用 🍞，正文保持文字；正文各项目各占一行、顺序相同；
    关键词 U 只放在正文最后一行行末，不能删。例如：
        都有时  标题：1230周三有💰、元旦🍞、衢气🔴152
                正文：261230周三07:33有新债
                     261230周三07:33元旦馒头，270101周五-270103周日休息
                     261230周三07:34衢州aqi🔴152U
    """
    if kzz_at is None and aqi is None and mantou is None:
        return None
    if aqi is not None and aqi_at is None:
        raise ValueError("aqi_at is required when aqi is given")

    labels = []
    lines = []
    if kzz_at is not None:
        labels.append("有💰")
        lines.append(format_kzz_line(kzz_at))
    if mantou is not None:
        mantou_at, plan = mantou
        labels.append(f"{plan['short']}🍞")
        lines.append(format_mantou_line(plan, mantou_at))
    if aqi is not None:
        labels.append(aqi_color_text(aqi))
        lines.append(format_aqi_line(aqi, aqi_at))
    title = f"{now:%m%d}{weekday_cn(now)}" + "、".join(labels)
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
    parser = argparse.ArgumentParser(description="衢州 AQI、新债与节前馒头的钉钉提醒")
    parser.add_argument(
        "--mode",
        choices=("morning", "aqi"),
        default="morning",
        help="morning：新债 + 馒头 + AQI；aqi：只检查 AQI",
    )
    parser.add_argument(
        "--state",
        default="",
        help="记录当天是否已推送过 AQI / 馒头提醒的 JSON 文件",
    )
    args = parser.parse_args()

    now = datetime.now(CST)
    today = now.strftime("%Y-%m-%d")
    state_path = Path(args.state) if args.state else None
    state = load_state(state_path)
    aqi_pushed_today = state.get("aqi_pushed_date") == today
    mantou_pushed_today = state.get("mantou_pushed_date") == today
    failed = False

    kzz_at: datetime | None = None
    mantou: tuple[datetime, dict] | None = None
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
        except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响其他推送
            failed = True
            print(f"可转债接口失败：{exc}", file=sys.stderr)

        if mantou_pushed_today:
            print(f"今天（{today}）已经推送过馒头提醒，本次不再推送。")
        else:
            try:
                plan = find_mantou(now.date(), load_holiday_days(now.date()))
                if plan is not None:
                    mantou_at = datetime.now(CST)
                    mantou = (mantou_at, plan)
                    print(f"检测到放假前 2 天：{format_mantou_line(plan, mantou_at)}")
                else:
                    print("今天不是任何假期开始前 2 天，不提醒馒头。")
            except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响其他推送
                failed = True
                print(f"节假日数据失败：{exc}", file=sys.stderr)
    else:
        print("本次只检查 AQI，不检查可转债和馒头。")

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
        except Exception as exc:  # noqa: BLE001 - 失败要让任务变红，但不影响其他推送
            failed = True
            print(f"WAQI 失败：{exc}", file=sys.stderr)

    message = build_message(now, kzz_at, aqi_alert, aqi_at, mantou)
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
    state_changed = False
    if aqi_alert is not None and state_path is not None:
        state["aqi_pushed_date"] = today
        state_changed = True
    if mantou is not None and state_path is not None:
        state["mantou_pushed_date"] = today
        state_changed = True
    if state_changed:
        save_state(state_path, state)
        print(f"已记录今天（{today}）推送过 AQI / 馒头提醒。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
