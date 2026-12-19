"""仅保存用户显式指定的偏好标签。调用方提供事务与服务端生成的身份。

这里不读订单或会话表，不保存原话，也不根据一次购物选择推断长期偏好。
"""

import hashlib
import re
import secrets
import sqlite3
import unicodedata

_LABELS = {"keyboard_sound": "键盘声音", "color": "颜色", "budget": "补差上限"}
_CLEAR = {
    "键盘声音": "keyboard_sound",
    "键盘": "keyboard_sound",
    "声音": "keyboard_sound",
    "颜色": "color",
    "预算": "budget",
    "补差": "budget",
    "补差价": "budget",
}
_SOUND = {"低噪声": "安静", "低噪": "安静", "静音": "安静", "安静": "安静", "清脆": "清脆"}
_HINT = "未保存偏好。请单独说「记住我喜欢安静的键盘」「记住我喜欢白色」或「记住我最多补差价50元」。"


def init(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS preferences (
        profile_hash TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(profile_hash, kind))""")


def new_profile() -> str:
    """只由服务端创建。延续会话时从已验证的旧会话取回这个值。"""
    return secrets.token_urlsafe(32)


def _owner(profile_id: str) -> str:
    if not profile_id:
        raise ValueError("缺少偏好身份")
    return hashlib.sha256(profile_id.encode()).hexdigest()


def preferences(db: sqlite3.Connection, profile_id: str) -> list[dict[str, str]]:
    rows = db.execute(
        "SELECT kind, value FROM preferences WHERE profile_hash=? ORDER BY kind",
        (_owner(profile_id),),
    )
    return [{"key": key, "value": value} for key, value in rows]


def _parse(clause: str) -> tuple[str, str] | None:
    """只接收白名单中的完整短句，避免从否定句、历史订单或授权语句截取关键词。"""
    clause = re.sub(r"^(?:我(?:的)?)?(?:更喜欢|喜欢|偏爱|偏好|优先考虑)?", "", clause)
    sound = re.fullmatch(r"(安静|低噪声?|静音|清脆)(?:的)?(?:机械)?键盘", clause)
    if sound:
        return "keyboard_sound", _SOUND[sound[1]]
    color = re.fullmatch(r"(?:颜色(?:选|是|为)?)?(白|黑|蓝)色", clause)
    if color:
        return "color", color[1] + "色"
    budget = re.fullmatch(
        r"(?:最多(?:加|补(?:差价)?)|补差(?:价)?(?:上限|预算|不超过|最多)(?:是|为)?)"
        r"([0-9]{1,4})(?:元|块钱?)",
        clause,
    )
    if budget:
        return "budget", f"{int(budget[1])}元"
    return None


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).rstrip("。!")


def handle(db: sqlite3.Connection, profile_id: str, text: str) -> str | None:
    """处理明确的偏好管理指令，返回本轮回复。普通售后消息交给上层继续处理。"""
    text = re.sub(r"^(?:请|麻烦)?(?:帮我)?", "", _normalize(text))
    if re.fullmatch(r"(?:查看|看看|显示)(?:我的)?(?:偏好|偏好设置)\??", text):
        rows = preferences(db, profile_id)
        details = "，".join(_LABELS[r["key"]] + "为" + r["value"] for r in rows)
        return details + "。这些偏好只用于推荐。" if rows else "尚未保存偏好。"

    delete = re.fullmatch(
        r"(?:忘记|清空|删除|忘掉)(?:我的)?(全部|所有|键盘声音|键盘|声音|颜色|预算|补差价?)?(?:的)?偏好",
        text,
    )
    if delete:
        owner = _owner(profile_id)
        key = _CLEAR.get(delete[1])
        if key:
            db.execute("DELETE FROM preferences WHERE profile_hash=? AND kind=?", (owner, key))
            return f"已清除{_LABELS[key]}偏好。"
        db.execute("DELETE FROM preferences WHERE profile_hash=?", (owner,))
        return "已清除全部偏好。"

    save = re.fullmatch(r"(?:记住|记下)(?:我的偏好)?:?(.+)", text)
    if not save:
        return None
    updates = {}
    for clause in re.split(r"[,、;]", save[1]):
        pair = _parse(clause)
        if not pair:
            return _HINT
        key, value = pair
        if key in updates and updates[key] != value:
            return f"未保存偏好。请为{_LABELS[key]}指定一个值。"
        updates[key] = value

    owner = _owner(profile_id)
    db.executemany(
        """INSERT INTO preferences (profile_hash, kind, value) VALUES (?,?,?)
           ON CONFLICT(profile_hash,kind) DO UPDATE SET value=excluded.value""",
        [(owner, key, value) for key, value in updates.items()],
    )
    details = "，".join(_LABELS[k] + "为" + v for k, v in updates.items())
    return f"已记住{details}。下次推荐会参考这些偏好，不会自动提交申请。"


def recall(db: sqlite3.Connection, profile_id: str, text: str) -> list[dict[str, str]]:
    """只为相关商品返回偏好。当前输入已明确的属性不再由旧记忆补充。"""
    text = _normalize(text)
    if not re.search(r"键盘|耳机|鼠标|温控器", text):
        return []
    if re.search(r"退货|退款|撤销|取消|确认|不(?:用|要|参考|考虑|按).*偏好|忽略.*偏好", text):
        return []
    wanted = set()
    if "键盘" in text and not re.search(r"[红青茶黑银]轴|安静|静音|噪|清脆|吵|声音|响", text):
        wanted.add("keyboard_sound")
    if re.search(r"耳机|鼠标", text) and not re.search(
        r"雾灰|[红橙黄绿蓝紫黑白灰粉](?:色|的|款)", text
    ):
        wanted.add("color")
    if not re.search(
        r"[0-9零一二三四五六七八九十百千万两]+(?:元|块)|[¥￥]|不补|不限预算|预算不限|不加钱"
        r"|(?:预算|补|加|不超|最多|上限|差价)[^0-9]{0,10}[0-9]",
        text,
    ):
        wanted.add("budget")
    return [row for row in preferences(db, profile_id) if row["key"] in wanted]
