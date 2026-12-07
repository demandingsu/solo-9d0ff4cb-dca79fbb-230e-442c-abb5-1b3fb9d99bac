#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盲文并击键盘确认工具 —— Python 标准库网页服务。

职责：
  1. 提供 web/ 下的单页网页（HTML/CSS/JS，无第三方依赖）；
  2. 保存老师填写的六点原键/备用键与本课点组配置；
  3. 接收浏览器采集的一轮按键事件，按规则判定 通过/未通过/失焦作废；
  4. 以“实体键集合”为键保存最近一次有效试按，供不同摆法共用；
  5. 枚举 2^6=64 种摆法，按题目规则计算推荐与“下一组要试的键”。

运行：
  python3 server.py            # 默认 0.0.0.0:8000
  HOST=127.0.0.1 PORT=8011 python3 server.py
"""

from __future__ import annotations

import json
import re
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"

DOT_COUNT = 6
LETTER_RE = re.compile(r"^[a-z]$")
MAX_GROUPS = 32
MAX_TRIALS_KEEP = 500

# 出厂预填：原键为常见盲文六键位 f d s / j k l，备用键取相邻字母，
# 12 个键互不相同。老师可在网页上任意修改。
DEFAULT_DOTS = [
    {"primary": "f", "backup": "r"},  # 点 1（左手食指）
    {"primary": "d", "backup": "e"},  # 点 2（左手中指）
    {"primary": "s", "backup": "w"},  # 点 3（左手无名指）
    {"primary": "j", "backup": "u"},  # 点 4（右手食指）
    {"primary": "k", "backup": "i"},  # 点 5（右手中指）
    {"primary": "l", "backup": "o"},  # 点 6（右手无名指）
]
DEFAULT_GROUPS = [[0], [0, 1], [0, 1, 2]]  # 本课示例点组：1 / 12 / 123


# ---------------------------------------------------------------------------
# 纯逻辑：配置校验、轮次判定、摆法分析（不依赖网络，便于测试）
# ---------------------------------------------------------------------------

def normalize_letter(value) -> str:
    """把输入规范成单个小写字母；非法则抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError("键位必须是字母")
    ch = value.strip().lower()
    if not LETTER_RE.match(ch):
        raise ValueError(f"“{value}”不是单个字母键（a-z）")
    return ch


def validate_config(payload) -> dict:
    """校验并规范化配置。返回干净的 config；任何问题抛 ValueError(中文信息)。"""
    if not isinstance(payload, dict):
        raise ValueError("配置内容格式不正确")

    raw_dots = payload.get("dots")
    if not isinstance(raw_dots, list) or len(raw_dots) != DOT_COUNT:
        raise ValueError("必须为六个点各填写原键和备用键（共 6 行）")

    dots = []
    seen = {}
    for i, row in enumerate(raw_dots):
        if not isinstance(row, dict):
            raise ValueError(f"第 {i + 1} 个点的键位格式不正确")
        primary = normalize_letter(row.get("primary", ""))
        backup = normalize_letter(row.get("backup", ""))
        for slot, key in (("primary", primary), ("backup", backup)):
            if key in seen:
                raise ValueError(
                    f"12 个键必须互不相同：字母 {key.upper()} 同时被"
                    f"第 {seen[key][0] + 1} 点{seen[key][1]}与第 {i + 1} 点"
                    f"{'原键' if slot == 'primary' else '备用键'}占用"
                )
            seen[key] = (i, "原键" if slot == "primary" else "备用键")
        dots.append({"primary": primary, "backup": backup})

    raw_groups = payload.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        raise ValueError("请至少填写一个本课会用到的点组")
    if len(raw_groups) > MAX_GROUPS:
        raise ValueError(f"点组最多 {MAX_GROUPS} 个")

    groups = []
    group_sets = set()
    for gi, g in enumerate(raw_groups):
        if not isinstance(g, list) or not g:
            raise ValueError(f"第 {gi + 1} 个点组为空：每个点组至少包含一个点")
        dots_in_group = []
        for d in g:
            if isinstance(d, bool) or not isinstance(d, int) or not (0 <= d < DOT_COUNT):
                raise ValueError(f"第 {gi + 1} 个点组包含非法点位：{d!r}")
            if d not in dots_in_group:
                dots_in_group.append(d)
        dots_in_group.sort()
        sig = tuple(dots_in_group)
        if sig in group_sets:
            raise ValueError(f"点组 {group_label(dots_in_group)} 重复填写")
        group_sets.add(sig)
        groups.append(dots_in_group)

    return {"dots": dots, "groups": groups}


def group_label(dots) -> str:
    """点位列表 -> 紧凑标签，如 [0, 1] -> '12'（点号从 1 开始）。"""
    return "".join(str(d + 1) for d in sorted(dots))


def key_set_key(letters) -> str:
    """一组实体键的规范标识：字母排序后拼接，如 ['d','f'] -> 'df'。"""
    return "".join(sorted(letters))


def code_for_letter(letter: str) -> str:
    """配置字母 -> 浏览器 KeyboardEvent.code（物理键位）。"""
    return "Key" + letter.upper()


def evaluate_round(events, expected_codes, blurred: bool):
    """根据浏览器采集的事件流判定一轮结果。

    返回 (verdict, reasons, detail)：
      verdict: 'pass' | 'fail' | 'void'
      reasons: ['missing-chord' / 'extra-keys' / 'blur']
      detail : {chordEver, extraCodes, maxSimultaneous, eventCount}

    规则（题目）：
      - 失焦 -> 作废（void），不进入证据；
      - 否则指定键曾全部同时按住 -> chordEver；
      - 整轮没有收到任何多余键（任何不在指定集合内的 keydown）；
      - 两者同时满足才 pass。
    """
    expected = set(expected_codes)
    detail = {
        "chordEver": False,
        "extraCodes": [],
        "extraLetters": [],
        "maxSimultaneous": 0,
        "eventCount": 0,
        "downCount": 0,
    }

    if blurred:
        return "void", ["blur"], detail

    if not isinstance(events, list):
        events = []

    down = set()
    extra_seen = []
    extra_set = set()

    for ev in events:
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        code = ev.get("code")
        if not isinstance(code, str) or not code:
            continue
        detail["eventCount"] += 1
        if etype == "down":
            if code in down:
                continue  # 重复事件/自动重复，状态幂等
            down.add(code)
            detail["downCount"] += 1
            detail["maxSimultaneous"] = max(detail["maxSimultaneous"], len(down))
            if code not in expected and code not in extra_set:
                extra_set.add(code)
                extra_seen.append(code)
            if expected and expected.issubset(down):
                detail["chordEver"] = True
        elif etype == "up":
            down.discard(code)

    detail["extraCodes"] = extra_seen
    detail["extraLetters"] = [code_letter(c) or c for c in extra_seen]

    reasons = []
    if not detail["chordEver"]:
        reasons.append("missing-chord")
    if extra_seen:
        reasons.append("extra-keys")
    verdict = "pass" if not reasons else "fail"
    return verdict, reasons, detail


def code_letter(code: str):
    """把 KeyF 这类 code 还原成小写字母；非字母键返回 None。"""
    if re.fullmatch(r"Key[A-Z]", code or ""):
        return code[-1].lower()
    return None


def iter_layouts(config: dict):
    """枚举全部 64 种摆法。bits 第 i 位为 1 表示第 i 点用备用键。"""
    dots = config["dots"]
    groups = config["groups"]
    for bits in range(1 << DOT_COUNT):
        keys = [
            dots[i]["backup"] if (bits >> i) & 1 else dots[i]["primary"]
            for i in range(DOT_COUNT)
        ]
        gviews = []
        for gi, g in enumerate(groups):
            gkeys = [keys[i] for i in g]
            gviews.append(
                {
                    "index": gi,
                    "dots": list(g),
                    "label": group_label(g),
                    "keys": gkeys,
                    "keySet": key_set_key(gkeys),
                }
            )
        yield {
            "id": bits,
            "bits": bits,
            "swaps": bits.bit_count(),
            "keys": keys,
            "usingBackup": [bool((bits >> i) & 1) for i in range(DOT_COUNT)],
            "groups": gviews,
        }


def analyze(config: dict, evidence: dict) -> dict:
    """根据配置与证据（keySet -> 最近一次有效试按记录）计算推荐与引导目标。

    推荐规则（题目原文）：
      一套摆法所需的键组全通过（state == passing），
      且换键更少的摆法各有至少一组试按失败（每个低换键数摆法 state==excluded），
      才给出推荐。
    证据不足时给出下一组要试的键；全部摆法被排除时报无解。
    """
    layouts = []
    for layout in iter_layouts(config):
        state = "passing"
        for gv in layout["groups"]:
            trial = evidence.get(gv["keySet"])
            if trial is None:
                gv["evidence"] = None
                gv["trialId"] = None
                gv["trialTs"] = None
                if state == "passing":
                    state = "unknown"
            else:
                gv["evidence"] = trial["verdict"]  # 'pass' / 'fail'
                gv["trialId"] = trial["id"]
                gv["trialTs"] = trial.get("ts")
                if trial["verdict"] == "fail":
                    state = "excluded"
        layout["state"] = state
        layouts.append(layout)

    def sort_key(l):
        return (l["swaps"], l["bits"])

    ordered = sorted(layouts, key=sort_key)

    recommendable = []
    for layout in ordered:
        if layout["state"] != "passing":
            continue
        lower = [m for m in layouts if m["swaps"] < layout["swaps"]]
        if all(m["state"] == "excluded" for m in lower):
            recommendable.append(layout)

    recommendation = recommendable[0] if recommendable else None

    counts = {
        "layouts": len(layouts),
        "passing": sum(1 for l in layouts if l["state"] == "passing"),
        "excluded": sum(1 for l in layouts if l["state"] == "excluded"),
        "unknown": sum(1 for l in layouts if l["state"] == "unknown"),
        "recommendable": len(recommendable),
        "evidenceKeySets": len(evidence),
    }

    next_target = None
    status = "insufficient"

    if recommendation is not None:
        status = "recommended"
    else:
        alive = [l for l in layouts if l["state"] != "excluded"]
        if not alive:
            status = "no-solution"
        else:
            candidate = min(alive, key=sort_key)
            for gv in candidate["groups"]:
                if gv["evidence"] is None:
                    next_target = {
                        "groupIndex": gv["index"],
                        "dots": gv["dots"],
                        "label": gv["label"],
                        "bits": candidate["bits"],
                        "layoutId": candidate["id"],
                        "swaps": candidate["swaps"],
                        "keys": gv["keys"],
                        "keySet": gv["keySet"],
                    }
                    break
            # 理论上不会出现 alive 但找不到未测组（全 pass 即 passing 且应可推荐）
            if next_target is None and candidate["state"] == "passing":
                status = "recommended"
                recommendation = min(
                    (l for l in ordered if l["state"] == "passing"
                     and all(m["state"] == "excluded"
                              for m in layouts if m["swaps"] < l["swaps"])),
                    key=sort_key,
                    default=None,
                )

    groups_meta = [
        {"index": i, "dots": list(g), "label": group_label(g)}
        for i, g in enumerate(config["groups"])
    ]

    return {
        "status": status,
        "recommendation": recommendation,
        "recommendable": recommendable,
        "next": next_target,
        "counts": counts,
        "layouts": layouts,
        "groups": groups_meta,
    }


# ---------------------------------------------------------------------------
# 服务端状态
# ---------------------------------------------------------------------------

class AppState:
    def __init__(self):
        self.lock = threading.RLock()
        self.config = validate_config(
            {"dots": DEFAULT_DOTS, "groups": DEFAULT_GROUPS}
        )
        self.trials = []          # 全部轮次记录（含作废），新的在后
        self.evidence = {}         # keySet -> 最近一次有效（非 void）试按
        self.next_id = 1
        self.room_manager = RoomManager()  # 学生↔老师双机协作房间

    def replace_config(self, payload) -> dict:
        config = validate_config(payload)
        with self.lock:
            # 键位/点组一旦改变，旧证据对应的实体键集合已无意义，整体清空。
            self.config = config
            self.trials = []
            self.evidence = {}
            self.next_id = 1
            return config

    def clear_evidence(self):
        with self.lock:
            self.trials = []
            self.evidence = {}
            self.next_id = 1

    def add_trial(self, payload) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("试按数据格式不正确")
        try:
            gi = int(payload.get("groupIndex"))
            bits = int(payload.get("bits"))
        except (TypeError, ValueError):
            raise ValueError("缺少本轮目标（点组/摆法）")

        with self.lock:
            config = self.config
            if not (0 <= gi < len(config["groups"])):
                raise ValueError("点组编号不存在，请刷新页面后重试")
            if not (0 <= bits < (1 << DOT_COUNT)):
                raise ValueError("摆法编号不存在，请刷新页面后重试")

            group = config["groups"][gi]
            keys = [
                (config["dots"][i]["backup"] if (bits >> i) & 1
                 else config["dots"][i]["primary"])
                for i in group
            ]
            expected_codes = [code_for_letter(k) for k in keys]
            blurred = bool(payload.get("blurred"))
            events = payload.get("events", [])

            verdict, reasons, detail = evaluate_round(
                events, expected_codes, blurred
            )

            trial = {
                "id": self.next_id,
                "ts": time.time(),
                "groupIndex": gi,
                "groupLabel": group_label(group),
                "dots": list(group),
                "bits": bits,
                "swaps": bits.bit_count(),
                "keys": keys,
                "codes": expected_codes,
                "keySet": key_set_key(keys),
                "verdict": verdict,
                "reasons": reasons,
                "detail": detail,
                "blurred": blurred,
            }
            self.next_id += 1
            self.trials.append(trial)
            if len(self.trials) > MAX_TRIALS_KEEP:
                self.trials = self.trials[-MAX_TRIALS_KEEP:]
            if verdict != "void":
                # 同一组实体键只认最近一次有效试按（pass/fail 都覆盖旧结果）。
                self.evidence[trial["keySet"]] = trial
            return trial

    def snapshot(self) -> dict:
        with self.lock:
            analysis = analyze(self.config, self.evidence)
            recent = list(reversed(self.trials[-30:]))
            return {
                "config": self.config,
                "analysis": analysis,
                "recentTrials": recent,
                "evidenceCount": len(self.evidence),
                "serverTime": time.time(),
            }


# ---------------------------------------------------------------------------
# 双机协作：学生把本轮指导页共享给老师，老师实时看按住的实体键并发「请松开」
#
# 语义（题目要求）：
#   - 学生开始试按后创建一个房间，房间里保存“本轮指导页”快照（目标点组/键位）；
#   - 学生端持续上报当前按住的实体键，每个按键实例带一次性 pressId
#     （同键松手后再按下会得到新 pressId，因此能区分“老师点的那次”）；
#   - 老师端看到按住的键，点一枚即创建一条 nudge（请松开），
#     同一房间同时只允许一条未处理完（sent/shown）的提示；
#   - 学生端收到 sent 后自行核对 pressId 是否仍是当前按住的那一次：
#       仍是 -> 亮提示并回报 shown；随后该 pressId 的 keyup 到达 -> 回报 complied；
#       已不是（已松手，哪怕同键重按）-> 不显示，直接回报 missed；
#   - 试按结束 / 失焦作废 -> round-end，所有未完成 nudge 置 dismissed（收起）；
#     下一轮由学生创建新房间（新指导页链接）。
# ---------------------------------------------------------------------------

ROOM_ID_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")
SAFE_CODE_RE = re.compile(r"^[A-Za-z0-9_:.-]{1,32}$")
PRESS_ID_RE = re.compile(r"^[A-Za-z0-9_:.-]{1,64}$")

NUDGE_OPEN_STATUSES = ("sent", "shown")
NUDGE_TERMINAL_STATUSES = ("complied", "missed", "dismissed")
ROOM_TTL_SECONDS = 24 * 3600
MAX_ROOMS = 200


class RoomAPIError(Exception):
    """协作接口的可预期错误，status 为建议 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def detect_lan_ips():
    """尽力探测本机局域网 IPv4（用于提示“另一台电脑”访问地址）。"""
    ips = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        try:
            sock.connect(("8.8.8.8", 80))
            ips.add(sock.getsockname()[0])
        except OSError:
            pass
    finally:
        sock.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if ip and not ip.startswith("127."))


def clean_code(value) -> str:
    if not isinstance(value, str) or not SAFE_CODE_RE.match(value):
        raise RoomAPIError("按键标识不正确", 400)
    return value


def clean_press_id(value) -> str:
    if not isinstance(value, str) or not PRESS_ID_RE.match(value):
        raise RoomAPIError("按键实例标识不正确", 400)
    return value


class ShareRoom:
    def __init__(self, room_id: str, target: dict):
        self.id = room_id
        self.target = target if isinstance(target, dict) else {}
        now = time.time()
        self.created_at = now
        self.updated_at = now
        self.student_seen = 0.0      # 学生轮询/上报最近时间
        self.teacher_seen = 0.0      # 老师轮询最近时间
        self.round_active = True
        self.round_end_reason = None  # 'ended' | 'void'
        self.held = []               # [{code, pressId}]，当前按住的“按键实例”
        self.presence_at = 0.0
        self.nudges = []             # 按创建顺序
        self.next_nudge_id = 1

    def open_nudge(self):
        for n in self.nudges:
            if n["status"] in NUDGE_OPEN_STATUSES:
                return n
        return None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "target": self.target,
            "roundActive": self.round_active,
            "roundEndReason": self.round_end_reason,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "now": time.time(),
            "studentSeen": self.student_seen,
            "teacherSeen": self.teacher_seen,
            "presence": {"held": list(self.held), "updatedAt": self.presence_at},
            "nudges": [dict(n) for n in self.nudges],
            "openNudge": self.open_nudge(),
            "canSend": bool(self.round_active and self.open_nudge() is None),
        }


class RoomManager:
    """线程安全的内存房间表（教室单机工具，重启即清空，与试按状态一致）。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.rooms: dict[str, ShareRoom] = {}

    def _require(self, room_id: str) -> ShareRoom:
        if not isinstance(room_id, str) or not ROOM_ID_RE.match(room_id):
            raise RoomAPIError("房间号不正确", 404)
        room = self.rooms.get(room_id)
        if room is None:
            raise RoomAPIError("指导页链接不存在或已过期，请让学生重新发送", 404)
        return room

    def _sweep_locked(self, now: float):
        stale = [rid for rid, r in self.rooms.items()
                 if now - r.updated_at > ROOM_TTL_SECONDS]
        for rid in stale:
            del self.rooms[rid]
        if len(self.rooms) > MAX_ROOMS:
            overflow = len(self.rooms) - MAX_ROOMS
            oldest = sorted(self.rooms, key=lambda k: self.rooms[k].updated_at)[:overflow]
            for rid in oldest:
                del self.rooms[rid]

    def create_room(self, target) -> dict:
        if not isinstance(target, dict):
            raise RoomAPIError("本轮指导页内容不正确", 400)
        with self.lock:
            now = time.time()
            self._sweep_locked(now)
            room_id = None
            for _ in range(20):
                candidate = secrets.token_hex(4)  # 8 位十六进制，便于口头/手工输入
                if candidate not in self.rooms:
                    room_id = candidate
                    break
            if room_id is None:  # 理论上不会发生
                raise RoomAPIError("房间创建失败，请重试", 500)
            room = ShareRoom(room_id, target)
            self.rooms[room_id] = room
            return room.to_dict()

    def get_room(self, room_id: str, role: str | None = None) -> dict:
        with self.lock:
            room = self._require(room_id)
            now = time.time()
            room.updated_at = now
            if role == "teacher":
                room.teacher_seen = now
            elif role == "student":
                room.student_seen = now
            return room.to_dict()

    def update_presence(self, room_id: str, held, round_active) -> dict:
        with self.lock:
            room = self._require(room_id)
            if not isinstance(held, list) or len(held) > 32:
                raise RoomAPIError("当前按住按键数据格式不正确", 400)
            clean = []
            seen_codes = set()
            for item in held:
                if not isinstance(item, dict):
                    raise RoomAPIError("当前按住按键数据格式不正确", 400)
                code = clean_code(item.get("code"))
                press_id = clean_press_id(item.get("pressId"))
                if code in seen_codes:
                    continue
                seen_codes.add(code)
                clean.append({"code": code, "pressId": press_id})
            room.held = clean
            room.presence_at = time.time()
            room.updated_at = room.presence_at
            # round_active 以显式 round-end 为准；这里只接受布尔并记录，
            # 防止学生端异常时把已结束房间“复活”。
            if isinstance(round_active, bool) and round_active and not room.round_active:
                pass
            return room.to_dict()

    def create_nudge(self, room_id: str, code: str, press_id: str) -> tuple[dict, dict]:
        code = clean_code(code)
        press_id = clean_press_id(press_id)
        with self.lock:
            room = self._require(room_id)
            if not room.round_active:
                raise RoomAPIError("本轮试按已结束，请让学生发送新一轮的指导页链接", 409)
            if room.open_nudge() is not None:
                raise RoomAPIError("上一条「请松开」还没处理完，一条提示处理完才能发下一条", 409)
            nudge = {
                "id": room.next_nudge_id,
                "code": code,
                "letter": code_letter(code),
                "pressId": press_id,
                "status": "sent",          # sent -> shown -> complied
                                           # sent -> missed；任意开放 -> dismissed
                "createdAt": time.time(),
                "shownAt": None,
                "resolvedAt": None,
                "missReason": None,
                "dismissReason": None,
            }
            room.next_nudge_id += 1
            room.nudges.append(nudge)
            room.updated_at = nudge["createdAt"]
            return dict(nudge), room.to_dict()

    def report_nudge(self, room_id: str, nudge_id: int, status: str) -> tuple[dict, dict]:
        if status not in ("shown", "missed", "complied"):
            raise RoomAPIError("提示状态不正确", 400)
        try:
            nid = int(nudge_id)
        except (TypeError, ValueError):
            raise RoomAPIError("提示编号不正确", 400)
        with self.lock:
            room = self._require(room_id)
            nudge = next((n for n in room.nudges if n["id"] == nid), None)
            if nudge is None:
                raise RoomAPIError("提示不存在", 404)
            current = nudge["status"]
            allowed_transitions = {
                "sent": {"shown", "missed"},
                "shown": {"complied"},
            }
            if status in allowed_transitions.get(current, set()):
                now = time.time()
                nudge["status"] = status
                if status == "shown":
                    nudge["shownAt"] = now
                else:
                    nudge["resolvedAt"] = now
                if status == "missed":
                    nudge["missReason"] = "release-before-show"
            # 重复/迟到的回报（含 dismissed 后才到的 complied）幂等忽略，
            # 以服务端当前状态为准返回快照，由前端自行对账。
            room.updated_at = time.time()
            return dict(nudge), room.to_dict()

    def end_round(self, room_id: str, reason: str) -> dict:
        reason = reason if reason in ("ended", "void") else "ended"
        with self.lock:
            room = self._require(room_id)
            room.round_active = False
            room.round_end_reason = reason
            now = time.time()
            for nudge in room.nudges:
                if nudge["status"] in NUDGE_OPEN_STATUSES:
                    nudge["status"] = "dismissed"
                    nudge["resolvedAt"] = now
                    nudge["dismissReason"] = reason
            room.updated_at = now
            return room.to_dict()


# ---------------------------------------------------------------------------
# HTTP 处理
# ---------------------------------------------------------------------------

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
}


def build_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "BrailleChord/1.0"

        def log_message(self, fmt, *args):
            # 简洁日志，Docker logs 可见
            print(f"[{self.log_date_time_string()}] {self.address_string()} {fmt % args}",
                  flush=True)

        # ---- 工具 ----
        def send_json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_error_json(self, status, message):
            self.send_json({"error": message}, status=status)

        def read_json_body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ValueError("请求体过大")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("请求不是合法 JSON")
            if not isinstance(data, dict):
                raise ValueError("请求内容格式不正确")
            return data

        def serve_static(self, rel_path: str):
            if rel_path in ("", "/"):
                rel_path = "index.html"
            rel = urllib.parse.unquote(rel_path).lstrip("/")
            # 只允许 web 目录内的普通文件
            target = (WEB_DIR / rel).resolve()
            try:
                target.relative_to(WEB_DIR.resolve())
            except ValueError:
                self.send_error_json(404, "资源不存在")
                return
            if not target.is_file():
                self.send_error_json(404, "资源不存在")
                return
            ctype = CONTENT_TYPES.get(target.suffix.lower(),
                                      "application/octet-stream")
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            if target.name == "index.html":
                self.send_header("Cache-Control", "no-cache")
            else:
                self.send_header("Cache-Control", "max-age=300")
            self.end_headers()
            self.wfile.write(data)

        # ---- 路由 ----
        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path == "/api/health":
                self.send_json({"ok": True, "service": "braille-chord-check"})
                return
            if path == "/api/net-info":
                self.send_json({
                    "lanIps": detect_lan_ips(),
                    "port": self.server.server_address[1],
                })
                return
            if path == "/api/state":
                self.send_json(state.snapshot())
                return
            # 双机协作房间轮询（学生 ?role=student / 老师 ?role=teacher）
            m_room = re.fullmatch(r"/api/rooms/([A-Za-z0-9]{4,32})", path)
            if m_room:
                role = urllib.parse.parse_qs(parsed.query).get("role", [None])[0]
                try:
                    self.send_json(state.room_manager.get_room(m_room.group(1), role))
                except RoomAPIError as exc:
                    self.send_error_json(exc.status, str(exc))
                return
            # 老师端友好地址：/teacher.html?room=xxxx 或 /t/xxxx
            if path == "/teacher" or re.fullmatch(r"/t/[A-Za-z0-9]{4,32}", path):
                self.serve_static("teacher.html")
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/api/"):
                self.send_error_json(404, "接口不存在")
                return
            self.serve_static(path)

        def do_PUT(self):
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != "/api/config":
                self.send_error_json(404, "接口不存在")
                return
            try:
                payload = self.read_json_body()
                state.replace_config(payload)
            except ValueError as exc:
                self.send_error_json(400, str(exc))
                return
            self.send_json(state.snapshot())

        def do_POST(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            try:
                if path == "/api/trials":
                    payload = self.read_json_body()
                    trial = state.add_trial(payload)
                    snap = state.snapshot()
                    snap["trial"] = trial
                    self.send_json(snap, status=201)
                    return
                if path == "/api/clear-evidence":
                    state.clear_evidence()
                    self.send_json(state.snapshot())
                    return
                # ---- 双机协作：房间 ----
                if path == "/api/rooms":
                    payload = self.read_json_body()
                    room = state.room_manager.create_room(payload.get("target"))
                    self.send_json({"roomId": room["id"],
                                    "teacherPath": f"/t/{room['id']}",
                                    "room": room}, status=201)
                    return

                m_presence = re.fullmatch(
                    r"/api/rooms/([A-Za-z0-9]{4,32})/presence", path)
                if m_presence:
                    payload = self.read_json_body()
                    room = state.room_manager.update_presence(
                        m_presence.group(1),
                        payload.get("held", []),
                        payload.get("roundActive"))
                    self.send_json({"room": room})
                    return

                m_nudges = re.fullmatch(
                    r"/api/rooms/([A-Za-z0-9]{4,32})/nudges", path)
                if m_nudges:
                    payload = self.read_json_body()
                    nudge, room = state.room_manager.create_nudge(
                        m_nudges.group(1),
                        payload.get("code", ""),
                        payload.get("pressId", ""))
                    self.send_json({"nudge": nudge, "room": room}, status=201)
                    return

                m_report = re.fullmatch(
                    r"/api/rooms/([A-Za-z0-9]{4,32})/nudges/(\d+)/report", path)
                if m_report:
                    payload = self.read_json_body()
                    nudge, room = state.room_manager.report_nudge(
                        m_report.group(1), int(m_report.group(2)),
                        payload.get("status", ""))
                    self.send_json({"nudge": nudge, "room": room})
                    return

                m_end = re.fullmatch(
                    r"/api/rooms/([A-Za-z0-9]{4,32})/round-end", path)
                if m_end:
                    payload = self.read_json_body() if self.headers.get("Content-Length") else {}
                    room = state.room_manager.end_round(
                        m_end.group(1), payload.get("reason", "ended"))
                    self.send_json({"room": room})
                    return

                self.send_error_json(404, "接口不存在")
            except RoomAPIError as exc:
                self.send_error_json(exc.status, str(exc))
            except ValueError as exc:
                self.send_error_json(400, str(exc))
            except Exception as exc:  # noqa: BLE001 - 任何意外都返回 JSON
                self.send_error_json(500, f"服务器内部错误：{exc}")

    return Handler


def create_server(host: str, port: int) -> ThreadingHTTPServer:
    state = AppState()
    httpd = ThreadingHTTPServer((host, port), build_handler(state))
    httpd.daemon_threads = True
    return httpd


def main():
    import os

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    httpd = create_server(host, port)
    print(f"盲文并击键盘确认服务已启动：http://{host}:{port}  "
          f"(网页目录 {WEB_DIR})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n收到中断，正在关闭…", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
