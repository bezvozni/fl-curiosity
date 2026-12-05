import sys
import base64
from types import SimpleNamespace
from pathlib import Path
from fl_curiosity.freelancehunt.legacy.browser import read_media_ranges, capture_media


class Response:
    status = 206

    def __init__(self, start, end, total, body, tag='"v1"'):
        self.headers = {
            "content-range": f"bytes {start}-{end}/{total}",
            "etag": tag,
            "content-type": "video/mp4",
        }
        self.value = body

    def body(self):
        return self.value


def check_ranges():
    value = read_media_ranges([Response(3, 5, 6, b"def"), Response(0, 3, 6, b"abcd")], max_bytes=10)
    assert value["body"] == b"abcdef" and value["method"] == "page_response_ranges"
    bad = [
        [Response(0, 1, 6, b"ab"), Response(3, 5, 6, b"def")],
        [Response(0, 3, 6, b"abcd"), Response(3, 5, 6, b"Xef")],
        [Response(0, 2, 6, b"abc"), Response(3, 5, 6, b"def", tag='"v2"')],
        [Response(0, 2, 6, b"ab")],
        [Response(0, 2, 6, b"abc", tag=None), Response(3, 5, 6, b"def", tag=None)],
        [Response(0, 2, 6, b"abc", tag='W/"v1"'), Response(3, 5, 6, b"def", tag='W/"v1"')],
    ]
    for parts in bad:
        try:
            read_media_ranges(parts, max_bytes=10)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid ranges accepted")
    try:
        read_media_ranges([Response(0, 5, 6, b"abcdef")], max_bytes=5)
    except ValueError:
        pass
    else:
        raise AssertionError("Oversized range accepted")
    print(
        "PASS: full range union, gaps, overlap conflicts, changed version, truncated body, missing validator, byte limit"
    )


def check_stream():
    class Session:
        def __init__(self):
            self.handlers = {}
            self.calls = []

        def on(self, event, handler):
            self.handlers[event] = handler

        def send(self, method, parameters=None):
            self.calls.append(method)
            if method == "Network.streamResourceContent":
                self.handlers["Network.dataReceived"](
                    {"requestId": "one", "data": base64.b64encode(b"def").decode()}
                )
                return {"bufferedData": base64.b64encode(b"abc").decode()}
            return {}

    session = Session()
    page = SimpleNamespace(context=SimpleNamespace(new_cdp_session=lambda page: session))
    captured = {"media": {}, "media_bytes": 0}
    assert capture_media(page, captured) is session
    event = {
        "requestId": "one",
        "response": {
            "url": "https://content.freelancehunt.com/test.mp4",
            "status": 206,
            "mimeType": "video/mp4",
            "headers": {
                "Content-Range": "bytes 0-5/6",
                "ETag": '"v1"',
                "Content-Type": "video/mp4",
            },
        },
    }
    session.handlers["Network.responseReceived"](event)
    part = captured["media"]["one"]
    assert part.body() == b"abcdef"  # bufferedData предшествует событиям, пришедшим во время send.
    assert read_media_ranges([part], max_bytes=10)["body"] == b"abcdef"
    part.value[:] = (
        b"abc"  # Прерванный ответ: известны только первые три байта заявленного диапазона.
    )
    assert part.headers["content-range"] == "bytes 0-2/6"
    assert read_media_ranges([part, Response(3, 5, 6, b"def")], max_bytes=10)["body"] == b"abcdef"
    session.handlers["Network.dataReceived"](
        {"requestId": "one", "data": base64.b64encode(b"overflow").decode()}
    )
    assert part.failed and not part.value
    assert session.calls == [
        "Network.enable",
        "Network.streamResourceContent",
    ]  # Команд повторного запроса нет.
    print("PASS: passive CDP capture, buffered/event ordering, aborted prefix, range overflow")


if __name__ == "__main__":
    check_ranges()
    check_stream()
