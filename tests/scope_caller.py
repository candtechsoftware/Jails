"""Check semantic tokens after a scoped defer. Run after building Jails."""
import tempfile
from pathlib import Path

from dot_completions import Client


def main():
    source = """temp_scope :: (arena: *Arena, caller := #scope_caller) #expand {
    temp_mark := begin_temp(arena);
    defer,scope(caller) end_temp(temp_mark);
}
arena_allocator :: inline (arena: *Arena) -> Allocator {
    result: Allocator = {arena_allocator_proc, arena};
    return result;
}
arena_allocator_proc :: () {}
"""
    with tempfile.TemporaryDirectory(prefix='jails-scope-') as directory:
        root = Path(directory)
        path = root / 'main.jai'
        path.write_text(source)
        client = Client(root)
        try:
            client.send('textDocument/didOpen', {'textDocument': {
                'uri': path.as_uri(), 'languageId': 'jai', 'version': 1, 'text': source}})
            legend = client.capabilities['semanticTokensProvider']['legend']['tokenTypes']
            data = client.request('textDocument/semanticTokens/full', {
                'textDocument': {'uri': path.as_uri()}})['data']
            row = col = 0
            lines = source.splitlines()
            declarations = {}
            for delta, offset, length, kind, flags in zip(*[iter(data)] * 5):
                row += delta
                col = offset if delta else col + offset
                if col == 0:
                    declarations[lines[row][:length]] = legend[kind]
            assert declarations.get('temp_scope') == 'macro', declarations
            for name in ('arena_allocator', 'arena_allocator_proc'):
                assert declarations.get(name) == 'function', declarations
        finally:
            client.close()


if __name__ == '__main__':
    main()
