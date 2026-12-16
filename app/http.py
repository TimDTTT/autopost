"""统一的 HTTP 客户端，测试时可以替换 TRANSPORT。"""
import httpx

TRANSPORT: httpx.BaseTransport | None = None


def client(timeout: float = 120.0) -> httpx.Client:
    return httpx.Client(transport=TRANSPORT, timeout=timeout)
