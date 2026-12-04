"""Offline documentation contracts; no network, installs or third-party modules."""
import json
from pathlib import Path
import re
import io
import posixpath
import subprocess
import tarfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DocumentationTests(unittest.TestCase):
    def test_frontmatter(self):
        text = (ROOT / 'SKILL.md').read_text(encoding='utf-8')
        self.assertTrue(text.startswith('---\n'))
        sections = text.split('---\n', 2)
        self.assertEqual(len(sections), 3)
        header = sections[1]
        for field in ('name: multicloud-docs-mcp', 'description:', 'license: MIT-0'):
            self.assertIn(field, header)
        # Metadata is the existing YAML flow mapping; trailing commas are valid YAML.
        self.assertEqual(header.count('{'), header.count('}'))
        metadata = header.split('metadata:\n', 1)[1]
        # This repository's YAML flow metadata is JSON-shaped with YAML commas.
        metadata = json.loads(re.sub(r',\s*([}\]])', r'\1', metadata))
        self.assertEqual(metadata['openclaw']['homepage'], 'https://github.com/Ricardodpalmeida/multicloud-docs')
        description = re.search(r'^description: (.+)$', header, re.M).group(1)
        self.assertIsInstance(json.loads(description), str)

    def test_relative_links(self):
        for path in [ROOT / 'SKILL.md', ROOT / 'README.md', *sorted((ROOT / 'references').glob('*.md')), ROOT / 'tests/SMOKE.md']:
            for target in re.findall(r'(?<!!)\[[^]\n]+\]\(([^)]+)\)', path.read_text()):
                if '://' not in target and not target.startswith('#'):
                    self.assertTrue((path.parent / target.split('#')[0]).is_file(), (path, target))

    def test_no_raw_transport_truncation_or_stateless_promise(self):
        active = '\n'.join(p.read_text() for p in [ROOT / 'SKILL.md', ROOT / 'README.md', ROOT / 'references/setup.md'])
        self.assertNotRegex(active, r'head -c|grep -oi?E?|one stateless|one HTTP call per lookup')
        self.assertIn('tools/list', active)
        self.assertIn('Mcp-Session-Id', active)
        self.assertIn('notifications/initialized', active)

    def test_evidence_and_routing(self):
        core = (ROOT / 'SKILL.md').read_text()
        for phrase in ('SKU', 'deployment', 'conflict', 'deprecated', 'not stated', 'mslearn-mcp', 'firebase.google.com', 'developer.android.com', 'ai.google.dev'):
            self.assertIn(phrase, core)
        self.assertRegex(core, r'(?i)absence.*(?:not|never).*unsupported')
        self.assertNotIn('Answer in these four labelled parts', core)

    def test_rpc_examples(self):
        messages = []
        for path in (ROOT / 'references').glob('*.md'):
            for block in re.findall(r'```json\n(.*?)\n```', path.read_text(), re.S):
                obj = json.loads(block)
                if obj.get('jsonrpc') == '2.0':
                    messages.append(obj)
                    self.assertIsInstance(obj['method'], str)
                    if obj['method'] == 'tools/call':
                        self.assertIsInstance(obj['params']['arguments'], dict)
        self.assertTrue(messages, 'Keep executable JSON-RPC examples testable')
        aws = [m for m in messages if m.get('params', {}).get('name') == 'aws___search_documentation']
        self.assertTrue(aws)
        self.assertIn('search_phrase', aws[0]['params']['arguments'])
        self.assertNotIn('query', aws[0]['params']['arguments'])

    def test_cli_examples_use_tool_specific_arguments(self):
        for path in [ROOT / 'README.md', ROOT / 'references/setup.md']:
            text = path.read_text()
            args = re.findall(r"--args '([^']+)'", text)
            self.assertTrue(args)
            for arg in args:
                obj = json.loads(arg)
                self.assertEqual(set(obj), {'search_phrase', 'limit'})
                self.assertEqual(obj['limit'], 3)
            self.assertIn('--output json', text)
        smoke = (ROOT / 'tests/SMOKE.md').read_text()
        args = [json.loads(s) for s in re.findall(r'`(\{[^`]+\})`', smoke)]
        self.assertEqual(len(args), 6)

    def test_export_excludes_developer_files(self):
        # --worktree-attributes checks current packaging rules even before commit.
        raw = subprocess.check_output(['git', 'archive', '--worktree-attributes', 'HEAD'], cwd=ROOT)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            names = archive.getnames()
            for member in archive.getmembers():
                if not member.isfile() or not member.name.endswith('.md'):
                    continue
                text = archive.extractfile(member).read().decode('utf-8')
                for target in re.findall(r'(?<!!)\[[^]\n]+\]\(([^)]+)\)', text):
                    if '://' not in target and not target.startswith('#'):
                        resolved = posixpath.normpath(posixpath.join(
                            posixpath.dirname(member.name), target.split('#')[0]))
                        self.assertIn(resolved, names, (member.name, target))
        self.assertIn('SKILL.md', names)
        self.assertIn('LICENSE', names)
        self.assertFalse(any(n.startswith(('tests', '.github')) for n in names))


if __name__ == '__main__':
    unittest.main()
