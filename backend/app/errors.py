"""共享异常：模拟请求回包断开等传输层故障，供领域服务表达"已写入但回包丢失"。"""
from __future__ import annotations

from typing import Any


class ReplyLostError(RuntimeError):
    """请求回包断开。

    written=False：请求在送达服务端前断开，服务端没有任何写入，可安全重发；
    written=True ：服务端已接受并完成写入，但回包在途中断开，必须走回执核对，
                   不得把本地未确认状态当成结论，也不得盲目重试。
    """

    def __init__(self, message: str, *, written: bool, receipt: dict[str, Any] | None = None):
        super().__init__(message)
        self.written = written
        self.receipt = receipt
