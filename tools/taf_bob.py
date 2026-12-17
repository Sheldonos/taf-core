#!/usr/bin/env python3
"""One-outcome interactive launcher for the Bob Shell 1.x CLI."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description='Finish a deliverable with IBM Bob Shell 1.x and TAF.')
    parser.add_argument('outcome', help='The requested result in one quoted sentence')
    goal = parser.parse_args().outcome.strip()
    skill = Path('.bob/skills/taf')
    runtime = skill / 'scripts/taf.pyz'
    if not runtime.is_file() or not (skill / 'SKILL.md').is_file():
        parser.error('Run from a project containing the TAF .bob folder.')
    if sys.version_info < (3, 11):
        parser.error('Python 3.11 or newer is required.')
    bob = shutil.which('bob')
    if not bob:
        parser.error('Bob Shell is unavailable. Select /taf in IBM Bob IDE Agent mode.')
    version = subprocess.run([bob, '--version'], capture_output=True, text=True, timeout=30)
    if version.returncode or not re.search(r'\b1\.\d+\.\d+\b', version.stdout):
        parser.error('In Bob Shell 2.x Agent mode, invoke $taf followed by the outcome.')
    command = [sys.executable, '-I', str(runtime), 'deliver', '--json']
    first = subprocess.run([*command, '--', goal], text=True, stdout=subprocess.PIPE)
    if first.returncode:
        print(first.stdout, file=sys.stderr)
        return first.returncode
    view = json.loads(first.stdout)
    print('TAF mapped', view['totals']['sources'], 'source(s). Opening interactive Bob.', flush=True)
    prompt = (
        'Read .bob/skills/taf/SKILL.md and follow this project skill to completion. '
        'Use the included .bob/skills/taf/references/contract.md. '
        'Do not run the launcher again. The exact requested outcome is the following JSON string:\n'
        + json.dumps(goal, ensure_ascii=False)
    )
    host = subprocess.run([bob, '--chat-mode', 'code', '--approval-mode', 'default', '-i', prompt])
    if host.returncode:
        return host.returncode
    final = subprocess.run([*command, '--check', '--', goal], text=True, stdout=subprocess.PIPE)
    if final.returncode not in (0, 1):
        print(final.stdout, file=sys.stderr)
        return final.returncode
    result = json.loads(final.stdout)
    counts = result['totals']
    print(f"TAF {result['domain_result']} · {counts['passed']}/{counts['tasks']} local checks passed.")
    print(result['context'])
    return final.returncode


if __name__ == '__main__':
    sys.exit(main())
