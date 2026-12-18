"""单个已送达订单的换货草案和确认回执。所有状态仅在进程内保存。"""

from collections.abc import Mapping
from dataclasses import dataclass
from threading import Lock
from uuid import uuid4


class StaleRevision(ValueError):
    """页面上的草案已过期或尚未创建。"""


class InvalidSelection(ValueError):
    """换货清单为空、商品不属于订单或目标规格不可选。"""


class ExchangeClosed(ValueError):
    """本订单已经提交了换货申请。"""


@dataclass(frozen=True)
class OrderLine:
    line_id: str
    current_variant: str
    alternatives: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    order_id: str
    revision: int
    changes: tuple[tuple[str, str], ...]  # (订单行 ID, 目标规格)


@dataclass(frozen=True)
class Receipt:
    request_id: str
    plan: Plan


class ExchangeOrder:
    """一笔订单只接受一次换货申请。调用方负责验证身份并按订单复用同一实例。"""

    def __init__(self, order_id: str, customer_id: str, lines: tuple[OrderLine, ...]):
        self._order_id = order_id
        self._customer_id = customer_id
        self._lines = {line.line_id: line for line in lines}
        if not lines or len(self._lines) != len(lines):
            raise ValueError("订单需要至少一行商品，且订单行 ID 不能重复")
        self._plan: Plan | None = None
        self._receipt: Receipt | None = None
        self._lock = Lock()

    @property
    def receipt(self) -> Receipt | None:
        """供本地演示及测试核对最终状态。"""
        with self._lock:
            return self._receipt

    def _check_owner(self, customer_id: str) -> None:
        if customer_id != self._customer_id:
            raise PermissionError("无权操作该订单")

    def propose(
        self,
        customer_id: str,
        changes: Mapping[str, str],
        expected_revision: int,
    ) -> Plan:
        """完整替换草案。首次创建传 0，编辑传用户看到的版本号。"""
        self._check_owner(customer_id)
        with self._lock:
            if self._receipt is not None:
                raise ExchangeClosed("本订单已提交过换货申请")
            current = self._plan.revision if self._plan else 0
            if current != expected_revision:
                raise StaleRevision("草案已更新，请查看最新方案")

            # 快照隔离调用方的后续修改。全部订单行通过校验后再更新版本。
            snapshot = tuple(changes.items())
            if not snapshot:
                raise InvalidSelection("请至少选择一件商品")
            for line_id, target in snapshot:
                line = self._lines.get(line_id)
                if line is None:
                    raise InvalidSelection(f"订单中没有商品 {line_id}")
                if target == line.current_variant or target not in line.alternatives:
                    raise InvalidSelection(f"{line_id} 无法换成 {target}")

            self._plan = Plan(self._order_id, current + 1, snapshot)
            return self._plan

    def confirm(self, customer_id: str, revision: int) -> Receipt:
        """由用户明确确认当前版本。重试只返回第一次提交的结果。"""
        self._check_owner(customer_id)
        with self._lock:
            if self._plan is None or self._plan.revision != revision:
                raise StaleRevision("确认无效，请重新核对当前换货方案")
            # 申请提交后禁止编辑，故同一订单和版本唯一对应这份回执。
            if self._receipt is None:
                self._receipt = Receipt(uuid4().hex, self._plan)
            return self._receipt
