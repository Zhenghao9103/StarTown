"""Bridge OpenSSH's binary stdio to the authenticated Google Colab SSH WebSocket."""
from contextlib import nullcontext
import os
import sys
from threading import Thread
from urllib.parse import urlencode, urlsplit, urlunsplit

import websocket


def connect():
    endpoint = urlsplit(os.environ["H3_COLAB_PROXY_URL"])
    if (
        endpoint.scheme != "https" or not endpoint.hostname
        or not endpoint.hostname.endswith(".colab.dev") or endpoint.username is not None
        or endpoint.port not in (None, 443)
    ):
        raise ValueError("Unexpected Colab proxy address.")
    query = urlencode([
        ("colab-runtime-proxy-token", os.environ["H3_COLAB_PROXY_TOKEN"]),
        ("colab-client-agent", "colab-cli"),
        ("colab-client-agent", "ssh-mode-proxy"),
    ])
    return websocket.create_connection(
        urlunsplit(("wss", endpoint.netloc, "/colab/ssh", query, "")),
        timeout=12, suppress_origin=True, redirect_limit=0,
        header={
            "X-Colab-Ssh-Pubkey": os.environ["H3_COLAB_SSH_PUBLIC_KEY"],
            "X-Colab-Client-Agent": "colab-cli",
        },
    )


def relay(connection):
    def upload():
        try:
            while data := sys.stdin.buffer.read1(65536):
                connection.send_binary(data)
        except (OSError, websocket.WebSocketException):
            pass
        finally:
            connection.abort()

    connection.settimeout(None)
    Thread(target=upload, daemon=True).start()
    try:
        while True:
            opcode, data = connection.recv_data()
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                break
            if opcode == websocket.ABNF.OPCODE_BINARY:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
    except (OSError, websocket.WebSocketException):
        pass
    finally:
        connection.abort()
    return 0


def main():
    try:
        connection = connect()
    except websocket.WebSocketBadStatusException as exc:
        print(f"Colab SSH returned HTTP {exc.status_code}.", file=sys.stderr)
        return 1
    except (KeyError, OSError, ValueError, websocket.WebSocketException) as exc:
        print(f"Colab SSH connection failed ({type(exc).__name__}).", file=sys.stderr)
        return 1

    if connection.getstatus() != 101:
        connection.close()
        print("Colab SSH WebSocket did not upgrade.", file=sys.stderr)
        return 1

    entry = nullcontext()
    try:
        if "H3_LOCAL_ENTRY_PORT" in os.environ:
            if __package__:
                from .local_comfyui_entry import managed_entry
            else:
                from local_comfyui_entry import managed_entry
            entry = managed_entry(int(os.environ["H3_LOCAL_ENTRY_PORT"]), int(os.environ["H3_SSH_FORWARD_PORT"]))
        with entry:
            return relay(connection)
    except (ImportError, KeyError, OSError, ValueError):
        print("The local ComfyUI entry failed. Try reconnect.", file=sys.stderr)
        connection.abort()
        return 1


if __name__ == "__main__":
    sys.exit(main())
