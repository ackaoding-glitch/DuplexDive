"""Voice-Confirmed Safety Gate for GUI Actions & Linux Shell Commands.

Classifies planned actions into three tiers:
  - `safe`:    Execute immediately (after flashing a brief cyan/emerald target highlight on X11).
  - `confirm`: Hold execution, render a pulsing amber ring + floating badge on the X11 screen,
               ask the user aloud via TTS, and wait for spoken `"确认/发吧"` or `"取消/算了"`.
  - `block`:   Refuse catastrophic / credential-exfiltrating operations outright.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Dict, List, Optional

VOICE_CONFIRM_YES_RE = re.compile(
    r"^(?:确认|确定|发吧|发送吧|执行|执行吧|可以|好的|好|继续|点吧|没问题|准许|同意|"
    r"好的执行|确认执行|确认发送|yes|yep|confirm|confirmed|go ahead|do it|send it|ok|okay)[！!。.,，\s]*$",
    re.IGNORECASE,
)

VOICE_CONFIRM_NO_RE = re.compile(
    r"^(?:取消|算了|别发|不要|不要发|别点|不要点|停|停下|停止|不对|放弃|撤回|"
    r"no|nope|cancel|abort|stop|don't|do not|never mind)[！!。.,，\s]*$",
    re.IGNORECASE,
)

SENSITIVE_WIDGET_KEYWORDS = (
    "发送",
    "提交",
    "删除",
    "移除",
    "清空",
    "支付",
    "付款",
    "转账",
    "购买",
    "下单",
    "格式化",
    "卸载",
    "注销",
    "退出登录",
    "send",
    "submit",
    "delete",
    "remove",
    "erase",
    "pay",
    "checkout",
    "purchase",
    "transfer",
    "uninstall",
    "sign out",
    "log out",
)

CHAT_OR_MAIL_APPS = (
    "飞书",
    "feishu",
    "lark",
    "wechat",
    "weixin",
    "微信",
    "telegram",
    "slack",
    "discord",
    "mail",
    "proton",
    "thunderbird",
    "gmail",
    "outlook",
)

BLOCKED_SHELL_PATTERNS = (
    re.compile(r"\brm\s+-[^\n]*r[^\n]*f\s+/(?:\s|$|\*)", re.IGNORECASE),
    re.compile(r"\b(?:mkfs|fdisk|parted|wipefs|shred)\b", re.IGNORECASE),
    re.compile(r"\bdd\s+if=", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\|:\s*&\s*\}\s*;:", re.IGNORECASE),
    re.compile(r"\b(?:shutdown|reboot|poweroff|init\s+0)\b", re.IGNORECASE),
    re.compile(r"(?:\.ssh/id_|/etc/shadow|\.env\b|gpts_config\.py)", re.IGNORECASE),
)

READONLY_SHELL_PREFIXES = (
    "ls",
    "pwd",
    "whoami",
    "id",
    "uname",
    "date",
    "uptime",
    "df",
    "du",
    "free",
    "ps",
    "pgrep",
    "cat",
    "head",
    "tail",
    "wc",
    "grep",
    "rg",
    "find",
    "which",
    "whereis",
    "stat",
    "file",
    "ip ",
    "ss ",
    "nvidia-smi",
    "lscpu",
    "lsblk",
    "lsusb",
    "pactl list",
    "pactl info",
    "xrandr --query",
    "xdpyinfo",
    "wmctrl -l",
    "git status",
    "git log",
    "git diff",
    "git branch",
    "git remote -v",
    "echo ",
)

SHELL_MUTATION_TOKENS = (
    ">",
    ">>",
    "rm ",
    "mv ",
    "cp ",
    "mkdir ",
    "rmdir ",
    "touch ",
    "chmod ",
    "chown ",
    "kill ",
    "pkill ",
    "killall ",
    "fuser -k",
    "apt ",
    "apt-get ",
    "dpkg ",
    "pip install",
    "pip uninstall",
    "systemctl ",
    "service ",
    "git push",
    "git reset",
    "git clean",
    "git checkout",
    "sed -i",
    "curl -X POST",
    "curl -d",
)


@dataclass
class SafetyVerdict:
    level: str  # "safe" | "confirm" | "block"
    reason: str = ""
    spoken_prompt: str = ""
    highlight_x: float = 0.0
    highlight_y: float = 0.0
    highlight_w: float = 0.0
    highlight_h: float = 0.0


def match_voice_confirmation(utterance: str) -> Optional[str]:
    """Return `'confirm'`, `'cancel'`, or `None` if utterance is a new instruction."""
    txt = (utterance or "").strip()
    if not txt:
        return None
    if VOICE_CONFIRM_YES_RE.match(txt):
        return "confirm"
    if VOICE_CONFIRM_NO_RE.match(txt):
        return "cancel"
    return None


def classify_shell_command(cmd: str) -> SafetyVerdict:
    s = (cmd or "").strip()
    if not s:
        return SafetyVerdict("safe")

    for pat in BLOCKED_SHELL_PATTERNS:
        if pat.search(s):
            return SafetyVerdict(
                level="block",
                reason=f"高危系统命令已拦截: {s[:60]}",
                spoken_prompt="这个系统命令涉及高危破坏或敏感凭证，我已自动拦截。",
            )

    low = s.lower()
    for tok in SHELL_MUTATION_TOKENS:
        if tok.lower() in low:
            return SafetyVerdict(
                level="confirm",
                reason=f"修改型命令: {s[:48]}",
                spoken_prompt=f"即将执行终端命令 {s[:36]}，请说确认或取消。",
            )

    # Multi-command chaining: every segment separated by |, &&, ; must be read-only
    segments = [seg.strip() for seg in re.split(r"(?:\|\||&&|\||;)", s) if seg.strip()]
    if segments and all(any(seg.lower().startswith(p) for p in READONLY_SHELL_PREFIXES) for seg in segments):
        return SafetyVerdict("safe")

    return SafetyVerdict(
        level="confirm",
        reason=f"非常规终端命令: {s[:48]}",
        spoken_prompt=f"需要运行命令 {s[:32]}，请说确认继续，或说取消放弃。",
    )


def evaluate_action_batch(
    actions: List[Dict[str, Any]],
    *,
    frontmost_app: str = "",
    user_utterance: str = "",
    require_confirm: bool = True,
) -> SafetyVerdict:
    """Inspect a batch of planned actions before execution.

    If the user explicitly pre-authorized sending/deleting in the current utterance
    (e.g. "直接点击发送不用问我"), only `block` rules still trigger; otherwise sensitive
    clicks / chat Return / mutating shell commands trigger `confirm`.
    """
    app_low = (frontmost_app or "").lower()
    in_chat_or_mail = any(k in app_low for k in CHAT_OR_MAIL_APPS)
    has_typed_text = False

    for act in actions:
        op = str(act.get("op") or "")
        if op == "type":
            has_typed_text = True
        elif op == "shell":
            verdict = classify_shell_command(str(act.get("command") or ""))
            if verdict.level == "block":
                return verdict
            if verdict.level == "confirm" and require_confirm:
                return verdict
        elif op in ("click", "double", "right_click") and require_confirm:
            label = str(act.get("label") or act.get("target_name") or "").lower()
            for kw in SENSITIVE_WIDGET_KEYWORDS:
                if kw in label:
                    return SafetyVerdict(
                        level="confirm",
                        reason=f"点击敏感控件「{act.get('label') or kw}」",
                        spoken_prompt=f"我已经定位到{act.get('label') or kw}按钮，请说确认执行，或者说取消。",
                        highlight_x=float(act.get("x") or 0.0),
                        highlight_y=float(act.get("y") or 0.0),
                        highlight_w=float(act.get("w") or 0.0),
                        highlight_h=float(act.get("h") or 0.0),
                    )
        elif op == "press" and require_confirm:
            key = str(act.get("key") or "").lower()
            if key in ("return", "enter") and in_chat_or_mail and has_typed_text:
                return SafetyVerdict(
                    level="confirm",
                    reason="在通讯/邮件应用中按回车发送",
                    spoken_prompt="内容已准备好，在聊天或邮件窗口按回车将直接发送，请说确认或取消。",
                    highlight_x=float(act.get("x") or 0.0),
                    highlight_y=float(act.get("y") or 0.0),
                )

    return SafetyVerdict("safe")
