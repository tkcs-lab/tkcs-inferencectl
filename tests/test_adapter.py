"""Run the production handler without loading model weights or serving a port."""

from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPResponse
import io
import json
from pathlib import Path
import runpy
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import deploy


ADAPTER = deploy.SOURCE / "runtime/serve_granite.py"
MODEL = "ibm-granite/granite-docling-v2-2b"
INFO = dict(path="/local/snapshot", revision="1188de9c73d1944d15bbd03ea8691fffe9d1ac09",
            repo=MODEL, mlx_vlm="0.8.6")


class ProductionAdapter(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()
        self.model, self.processor = MagicMock(), MagicMock()
        self.load = MagicMock(return_value=(self.model, self.processor))
        self.generate = MagicMock()
        self.prompt = MagicMock(return_value="private model prompt")
        self.image = MagicMock()
        self.modules = {
            "PIL": SimpleNamespace(Image=self.image),
            "mlx_vlm": SimpleNamespace(load=self.load, generate=self.generate),
            "mlx_vlm.prompt_utils": SimpleNamespace(apply_chat_template=self.prompt),
        }

    def start(self, *args):
        with patch.dict(sys.modules, self.modules), patch.object(sys, "argv", [str(ADAPTER), *args]), \
                patch.object(Path, "read_text", return_value=json.dumps(INFO)), \
                patch("http.server.HTTPServer") as server, redirect_stdout(self.log):
            runpy.run_path(str(ADAPTER))
        self.handler = server.call_args.args[1]
        server.assert_called_once_with((args[0], int(args[1])), self.handler)
        server.return_value.serve_forever.assert_called_once_with()
        self.load.assert_called_once_with(INFO["path"])

    def request(self, route, payload=None):
        body = b"" if payload is None else json.dumps(payload).encode()
        method = "GET" if payload is None else "POST"
        headers = f"{method} {route} HTTP/1.0\r\nContent-Length: {len(body)}\r\n\r\n"
        client, server = socket.socketpair()
        with client, server, redirect_stdout(self.log), redirect_stderr(self.log):
            client.settimeout(3)
            client.sendall(headers.encode() + body)
            self.handler(server, ("127.0.0.1", 1), None)
            with HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(response.getheader("Content-Type"), "application/json")
                return response.status, json.loads(response.read())

    def page(self, **params):
        content = [{"type": "text", "text": "<doclang>"},
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64,cGFnZQ=="}}]
        return self.request("/v1/chat/completions",
                            {"messages": [{"role": "user", "content": content}], **params})

    def test_refuse_invalid_binds_before_loading(self):
        for args in ((), ("127.0.0.1",), ("127.0.0.1", "3000", "extra"),
                     ("0.0.0.0", "3000"), ("::1", "3000"), ("localhost", "3000"),
                     ("224.0.0.1", "3000"), ("127.0.0.1;id", "3000"),
                     ("127.0.0.1", "0"), ("127.0.0.1", "65536"),
                     ("127.0.0.1", "03000"), ("127.0.0.1", "3000;id")):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.start(*args)
        with patch("socket.socket", side_effect=OSError), self.assertRaises(SystemExit):
            self.start("192.0.2.19", "3000")
        self.load.assert_not_called()

    def test_ethernet_health_and_model_contract(self):
        with patch("socket.socket") as sock:
            self.start("192.0.2.19", "21001")
            sock.return_value.__enter__.return_value.bind.assert_called_once_with(("192.0.2.19", 0))
        self.assertEqual(self.request("/healthz"), (200, dict(status="ok", model=MODEL,
                                                               revision=INFO["revision"], mlx_vlm="0.8.6")))
        self.assertEqual(self.request("/v1/models"), (200, {"object": "list",
                                                           "data": [{"id": MODEL, "object": "model"}]}))
        self.assertEqual(self.request("/other"), (404, {"error": "not found"}))
        self.generate.assert_not_called()

    def test_native_page_and_unmodified_response(self):
        self.start("127.0.0.1", "21002")
        text = "<doclang>private page –  \n</doclang>\n"
        self.generate.return_value = SimpleNamespace(text=text, prompt_tokens=4, generation_tokens=7)
        status, answer = self.page(max_tokens=20000)
        self.assertEqual(status, 200)
        self.assertRegex(answer["id"], r"^granite-[0-9]+$")
        self.assertEqual(answer["model"], MODEL)
        self.assertEqual(answer["object"], "chat.completion")
        self.assertEqual(answer["choices"], [{"index": 0, "finish_reason": "stop",
                                             "message": {"role": "assistant", "content": text}}])
        self.assertEqual(answer["usage"], dict(prompt_tokens=4, completion_tokens=7, total_tokens=11))
        self.assertEqual(self.image.open.call_args.args[0].getvalue(), b"page")
        convert = self.image.open.return_value.__enter__.return_value.convert
        convert.assert_called_once_with("RGB")
        path = convert.return_value.save.call_args.args[0]
        self.assertEqual(path.name, "page.png")
        self.assertTrue(path.parent.name.startswith("granite-page-"))
        self.assertFalse(path.parent.exists())
        self.prompt.assert_called_once_with(self.processor, self.model.config, "<doclang>", num_images=1)
        self.generate.assert_called_once_with(self.model, self.processor, "private model prompt",
                                              image=[str(path)], max_tokens=16384, temperature=0.0,
                                              verbose=False)
        self.assertNotIn("private", self.log.getvalue())
        self.assertNotIn("cGFnZQ==", self.log.getvalue())

    def test_reject_invalid_request_and_never_repair_inference(self):
        self.start("127.0.0.1", "21003")
        for params in ({"model": "private model"}, {"stream": True}, {"max_tokens": -1}):
            self.assertEqual(self.page(**params), (400, {"error": "invalid page request"}))
        self.generate.assert_not_called()
        self.generate.return_value = SimpleNamespace(text="<doclang>private partial result")
        self.assertEqual(self.page(), (502, {"error": "native page inference failed"}))
        self.assertEqual(self.generate.call_args.kwargs["max_tokens"], 16384)
        self.generate.side_effect = ValueError("private failure")
        self.assertEqual(self.page(max_tokens=8), (502, {"error": "native page inference failed"}))
        self.assertEqual(self.generate.call_args.kwargs["max_tokens"], 8)
        self.assertNotIn("private", self.log.getvalue())
        self.assertNotIn("<doclang>", self.log.getvalue())
