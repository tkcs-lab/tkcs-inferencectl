"""Granite-Docling transport. Return the model's exact DocLang without repair."""
import base64
import io
import ipaddress
import json
import socket
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from PIL import Image
from mlx_vlm import generate, load
from mlx_vlm.prompt_utils import apply_chat_template

MODEL = 'ibm-granite/granite-docling-v2-2b'

def endpoint(args):
    try:
        host, port = args
        ip = ipaddress.IPv4Address(host)
        if (str(ip) != host or ip.packed[0] == 0 or ip.is_multicast
                or ip.is_reserved or ip.is_link_local):
            raise ValueError
        number = int(port)
        if str(number) != port or not 1 <= number <= 65535:
            raise ValueError
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
        return host, number
    except (ValueError, OSError):
        raise SystemExit('Expected a local IPv4 bind address and decimal port') from None


BIND, PORT = endpoint(sys.argv[1:])
info = json.loads(Path('model.json').read_text())
model, processor = load(info['path'])
print(f'Loaded {MODEL} revision {info["revision"]} with MLX-VLM {info["mlx_vlm"]}', flush=True)

class Handler(BaseHTTPRequestHandler):
    def respond(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/healthz':
            self.respond(200, {'status': 'ok', 'model': MODEL, 'revision': info['revision'], 'mlx_vlm': info['mlx_vlm']})
        elif self.path == '/v1/models':
            self.respond(200, {'object': 'list', 'data': [{'id': MODEL, 'object': 'model'}]})
        else:
            self.respond(404, {'error': 'not found'})

    def do_POST(self):
        if self.path != '/v1/chat/completions':
            return self.respond(404, {'error': 'not found'})
        try:
            length = int(self.headers['Content-Length'])
            if not 0 < length <= 64 * 1024 * 1024:
                raise ValueError('invalid request size')
            req = json.loads(self.rfile.read(length))
            if req.get('model', MODEL) != MODEL or req.get('stream', False):
                raise ValueError('unsupported model or streaming request')
            parts = []
            for msg in req['messages']:
                if msg['role'] != 'user':
                    raise ValueError('expected one user page prompt')
                content = msg['content']
                parts.extend([{'type': 'text', 'text': content}] if isinstance(content, str) else content)
            texts = [p['text'] for p in parts if p['type'] == 'text']
            urls = [p['image_url']['url'] for p in parts if p['type'] == 'image_url']
            if len(texts) != 1 or texts[0] != '<doclang>' or len(urls) != 1:
                raise ValueError('expected exactly one image and the native <doclang> prompt')
            head, encoded = urls[0].split(',', 1)
            if not (head.startswith('data:image/') and head.endswith(';base64')):
                raise ValueError('only inline page images are accepted')
            raw = base64.b64decode(encoded, validate=True)
            budget = min(16384, int(req.get('max_tokens') or 16384))
            if budget < 1:
                raise ValueError('invalid token budget')
        except Exception as exc:
            print('Rejected request:', type(exc).__name__, flush=True)
            return self.respond(400, {'error': 'invalid page request'})
        started = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix='granite-page-') as td:
                path = Path(td) / 'page.png'
                # Transport conversion to lossless RGB PNG, no content enhancement.
                with Image.open(io.BytesIO(raw)) as im:
                    im.convert('RGB').save(path)
                prompt = apply_chat_template(processor, model.config, texts[0], num_images=1)
                result = generate(model, processor, prompt, image=[str(path)],
                                  max_tokens=budget, temperature=0.0, verbose=False)
            doclang = result.text
            # A missing closing marker is a technical failure, not repaired content.
            if not isinstance(doclang, str) or '</doclang>' not in doclang:
                raise RuntimeError('missing DocLang closing tag')
            answer = {'id': 'granite-'+str(time.time_ns()), 'object': 'chat.completion',
                      'created': int(time.time()), 'model': MODEL,
                      'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': doclang},
                                   'finish_reason': 'stop'}]}
            if isinstance(getattr(result, 'prompt_tokens', None), int) and isinstance(getattr(result, 'generation_tokens', None), int):
                answer['usage'] = {'prompt_tokens': result.prompt_tokens,
                                   'completion_tokens': result.generation_tokens,
                                   'total_tokens': result.prompt_tokens + result.generation_tokens}
            print(f'Page completed in {time.monotonic()-started:.1f}s; {len(doclang)} characters', flush=True)
            self.respond(200, answer)
        except Exception as exc:
            # Never log the prompt or contractual text.
            print('Page inference failed:', type(exc).__name__, flush=True)
            try:
                self.respond(502, {'error': 'native page inference failed'})
            except (BrokenPipeError, ConnectionResetError):
                pass

print(f'Listening on {BIND}:{PORT}', flush=True)
HTTPServer((BIND, PORT), Handler).serve_forever()
