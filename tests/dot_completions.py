"""Exercise dot completion over LSP. Run after `jai build.jai`."""
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading


class Client:
    def __init__(self, root):
        server = Path(os.environ.get('JAILS_SERVER', Path(__file__).resolve().parents[1] / 'bin' / 'jails'))
        command = [str(server)]
        if os.environ.get('JAI_PATH'):
            command += ['-jai_path', os.environ['JAI_PATH']]
        self.process = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.messages = queue.Queue()
        self.request_id = 0
        self.root = root
        threading.Thread(target=self.read, daemon=True).start()
        self.capabilities = self.request('initialize', {'rootUri': root.as_uri(), 'capabilities': {}})['capabilities']
        self.send('initialized', {})

    def read(self):
        while True:
            headers = {}
            while True:
                line = self.process.stdout.readline()
                if not line:
                    self.messages.put({'error': 'server closed stdout'})
                    return
                if line == b'\r\n':
                    break
                key, value = line.decode().split(':', 1)
                headers[key.lower()] = value.strip()
            self.messages.put(json.loads(self.process.stdout.read(int(headers['content-length']))))

    def send(self, method, params, request_id=None):
        message = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if request_id is not None:
            message['id'] = request_id
        body = json.dumps(message).encode()
        self.process.stdin.write(f'Content-Length: {len(body)}\r\n\r\n'.encode() + body)
        self.process.stdin.flush()

    def request(self, method, params):
        self.request_id += 1
        self.send(method, params, self.request_id)
        while True:
            message = self.messages.get(timeout=15)
            assert 'error' not in message, message
            if message.get('id') == self.request_id:
                return message['result']

    def complete(self, source):
        offset = source.index('|')
        source = source.replace('|', '')
        uri = (self.root / f'completion{self.request_id}.jai').as_uri()
        self.send('textDocument/didOpen', {'textDocument': {
            'uri': uri, 'languageId': 'jai', 'version': 1, 'text': source}})
        before = source[:offset]
        return self.request('textDocument/completion', {
            'textDocument': {'uri': uri},
            'position': {'line': before.count('\n'), 'character': len(before.rsplit('\n', 1)[-1])},
            'context': {'triggerKind': 1}})

    def close(self):
        self.process.terminate()
        self.process.wait(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()


def main():
    with tempfile.TemporaryDirectory(prefix='jails-dot-') as directory:
        root = Path(directory)
        (root / 'main.jai').write_text('main :: () {}\n')
        client = Client(root)
        try:
            assert client.capabilities['textDocumentSync']['change'] == 1
            header = '''Thing :: struct { first_field: int; second_field: int; }
Outer :: struct { inner: Thing; children: []Thing; }
E :: enum { FIRST; SECOND; }
f :: (e: E) {}
'''
            cases = [
                ('main :: () { x: Thing; x.| }', {'first_field', 'second_field'}),
                ('main :: () { x: Thing; x.fi| }', {'first_field', 'second_field'}),
                ('main :: () { x: Thing; x.ff| }', {'first_field'}),
                ('main :: () { x: Thing; x.F| }', {'first_field'}),
                ('main :: () { x: Outer; x.inner.ff| }', {'first_field'}),
                ('main :: () { x: Thing; x.|', {'first_field', 'second_field'}),
                ('main :: () { e: E = .|; }', {'FIRST', 'SECOND'}),
                ('main :: () { e: E = .fi|; }', {'FIRST'}),
                ('main :: () { f(.|); }', {'FIRST', 'SECOND'}),
                ('main :: () { e: E; if e == .| {} }', {'FIRST', 'SECOND'}),
            ]
            for source, expected in cases:
                result = client.complete(header + source)
                assert isinstance(result, dict), (source, result)
                items = result['items']
                assert expected <= {item['label'] for item in items}, (source, items)
                assert not result['isIncomplete'], (source, result)
                # A null textEdit crashes some clients; absent is valid.
                assert all('textEdit' not in item or isinstance(item['textEdit'], dict) for item in items)

            # Assignment values must use the child type, never the enclosing
            # receiver, including assignments nested inside a parsed dot path.
            target_cases = [
                'x: Outer; x.children[0] = .|;',
                'x: Outer; x.children[0] = .fi|;',
                'x: Outer; x.inner = .|;',
                'x: Outer; if x.children[0] == .| {}',
                'x: Outer; x.children[0].|',
                'x: Outer; x.children[0] = .|',
            ]
            for source in target_cases:
                result = client.complete(header + 'main :: () { ' + source + ' }')
                assert isinstance(result, dict), (source, result)
                assert {item['label'] for item in result['items']} == {'first_field', 'second_field'}, (source, result)

            # A candidate beyond the result cap must remain reachable with fuzzy
            # input. Filtered lists must be refreshed as the query changes.
            fields = '\n'.join(f'field_{i}: int;' for i in range(2001))
            large = 'Large :: struct {\n' + fields + '\nlast_special_field: int; }\n'
            for query in ('lsf', 'LSF'):
                result = client.complete(large + f'main :: () {{ x: Large; x.{query}| }}')
                assert 'last_special_field' in {item['label'] for item in result['items']}, result
                assert result['isIncomplete'], result

            result = client.complete(header + 'main :: () { x: Thing = .{first_field = 1, |}; }')
            assert {item['label'] for item in result['items']} == {'second_field'}, result
            assert result['items'][0]['textEdit']['newText'] == 'second_field = ', result

            # Replay the font module's inferred `run` local through full buffer
            # updates, including a partially typed body and lines inserted above it.
            uri = (root / 'font.jai').as_uri()
            initial = 'Font_Run :: struct { texture: int; glyphs: []int; size: int; }\n'
            initial += 'run_from_text :: () -> Font_Run { return .{}; }\n'
            client.send('textDocument/didOpen', {'textDocument': {
                'uri': uri, 'languageId': 'jai', 'version': 1, 'text': initial}})
            snapshots = [
                initial + 'push_text :: () {\n    run := run_from_text();\n    run.\n}',
                '// inserted line\n\n' + initial + 'push_text :: () {\n    run := run_from_text();\n    for run.glyphs {\n        run.\n    }\n}',
            ]
            for version, source in enumerate(snapshots, 2):
                client.send('textDocument/didChange', {'textDocument': {'uri': uri, 'version': version},
                                                     'contentChanges': [{'text': source}]})
                offset = source.rindex('run.') + len('run.')
                before = source[:offset]
                result = client.request('textDocument/completion', {
                    'textDocument': {'uri': uri},
                    'position': {'line': before.count('\n'), 'character': len(before.rsplit('\n', 1)[-1])}})
                assert isinstance(result, dict), result
                assert {item['label'] for item in result['items']} == {'texture', 'glyphs', 'size'}, result
            print(f'Passed {len(cases) + len(target_cases) + len(snapshots) + 3} dot and struct-literal completion checks.')
        finally:
            client.close()


if __name__ == '__main__':
    main()
