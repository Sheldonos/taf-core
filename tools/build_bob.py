"""Bundle the Bob project skill with the local runtime. Python standard library only."""
from io import BytesIO
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]


def put(archive, name, data, mode=0o644):
    entry = ZipInfo(name)
    entry.external_attr = (0o100000 | mode) << 16
    archive.writestr(entry, data, compress_type=ZIP_DEFLATED)


def build(dest):
    runtime = BytesIO()
    with ZipFile(runtime, 'w') as app:
        put(app, '__main__.py', b'from taf.cli import main\nraise SystemExit(main())\n')
        for path in sorted((ROOT / 'src/taf').glob('*.py')):
            put(app, 'taf/' + path.name, path.read_bytes())
    with ZipFile(dest, 'w') as kit:
        put(kit, 'taf', (ROOT / 'tools/taf_bob.py').read_bytes(), 0o755)
        folder = '.bob/skills/taf/'
        for name in ('SKILL.md', 'references/contract.md'):
            put(kit, folder + name, (ROOT / folder / name).read_bytes())
        put(kit, folder + 'scripts/taf.pyz', runtime.getvalue())


if __name__ == '__main__':
    build(Path(sys.argv[1]) if len(sys.argv) == 2 else Path('taf-bob.zip'))
