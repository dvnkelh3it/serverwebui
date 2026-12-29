"""Optional HTTP/3 (QUIC) server -- a separate process, not gunicorn.

Run it independently of the Flask app (``main.py`` never imports it)::

    pip install aioquic
    python3 quic_server.py --host 127.0.0.1 --port 8443 \\
        --cert server.crt --key server.key

Routes (all JSON):

* ``GET /metrics`` -> :func:`metrics.snapshot` as ``application/json``
* ``GET /health``  -> ``{"ok": true}``
* anything else     -> ``404``

``aioquic`` and a real TLS certificate / private key are required.
Without ``aioquic`` installed the server prints a clear error and
exits with code 2; without ``--cert`` / ``--key`` argparse exits with
its usual code 2 as well (both arguments are required).
"""

import argparse
import asyncio
import json
import sys

import metrics


def parse_args(argv=None):
    """Parse ``--host`` / ``--port`` / ``--cert`` / ``--key``."""
    parser = argparse.ArgumentParser(
        description="Optional HTTP/3 (QUIC) metrics server (aioquic)"
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)"
    )
    parser.add_argument(
        "--port", type=int, default=8443, help="UDP port to listen on (default: 8443)"
    )
    parser.add_argument("--cert", required=True, help="TLS certificate file")
    parser.add_argument("--key", required=True, help="TLS private key file")
    return parser.parse_args(argv)


def handle_request(method, path):
    """Route one HTTP/3 request; return ``(status, body_bytes)``.

    Pure routing logic, kept separate from the QUIC plumbing so the
    route table is easy to read (and to test once ``aioquic`` is
    available).
    """
    route = path.split("?", 1)[0]
    if method == "GET" and route == "/metrics":
        try:
            return 200, json.dumps(metrics.snapshot()).encode()
        except Exception as exc:  # snapshot() is guarded, but be safe
            return 500, json.dumps({"error": str(exc)}).encode()
    if method == "GET" and route == "/health":
        return 200, json.dumps({"ok": True}).encode()
    return 404, json.dumps({"error": "not found"}).encode()


def main(argv=None):
    """Entry point: parse args, require aioquic, serve HTTP/3."""
    args = parse_args(argv)

    # aioquic is an optional dependency: only this server needs it.
    try:
        from aioquic.asyncio import QuicConnectionProtocol, serve
        from aioquic.h3.connection import H3_ALPN, H3Connection
        from aioquic.h3.events import HeadersReceived
        from aioquic.quic.configuration import QuicConfiguration
        from aioquic.quic.events import ProtocolNegotiated
    except ImportError:
        print(
            "Error: aioquic is not installed. "
            "Install it with `pip install aioquic` and re-run "
            "quic_server.py with --cert and --key.",
            file=sys.stderr,
        )
        return 2

    class MetricsHttp3Protocol(QuicConnectionProtocol):
        """QuicConnection (via QuicConnectionProtocol) + HTTP/3 handler.

        On ALPN negotiation for ``h3`` an :class:`H3Connection` is
        created; :class:`HeadersReceived` events are routed through
        :func:`handle_request` and answered with headers + a single
        data frame.
        """

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._http = None

        def quic_event_received(self, event):
            if isinstance(event, ProtocolNegotiated) and event.alpn_protocol in H3_ALPN:
                self._http = H3Connection(self.quic_connection)
            if self._http is not None:
                for http_event in self._http.handle_event(event):
                    self.http_event_received(http_event)

        def http_event_received(self, event):
            if not isinstance(event, HeadersReceived) or event.is_trailers:
                return
            method = ""
            path = ""
            for header, value in event.headers:
                if header == b":method":
                    method = value.decode()
                elif header == b":path":
                    path = value.decode()
            status, body = handle_request(method, path)
            try:
                self._http.send_headers(
                    stream_id=event.stream_id,
                    headers=[
                        (b":status", str(status).encode()),
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                )
                self._http.send_data(
                    stream_id=event.stream_id, data=body, end_stream=True
                )
                self.transmit()
            except Exception:
                # Client went away mid-response; nothing more to do.
                return

    configuration = QuicConfiguration(
        alpn_protocols=H3_ALPN,
        is_client=False,
    )
    try:
        configuration.load_cert_chain(args.cert, args.key)
    except Exception as exc:
        print(f"Error: could not load TLS certificate/key: {exc}", file=sys.stderr)
        return 2

    async def _serve():
        await serve(
            args.host,
            args.port,
            configuration=configuration,
            create_protocol=MetricsHttp3Protocol,
        )
        # serve() returns once listening; keep the process alive.
        await asyncio.Future()

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
