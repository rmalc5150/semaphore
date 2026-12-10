from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import backup


class BackupSelection(TestCase):
    def test_read_local_source_without_workspace_path_hooks(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'config.json'
            source.write_bytes(b'{"setting":true}')
            source.chmod(0o755)
            (root / 'link.json').symlink_to(source)
            with (patch.object(backup, 'ROOT', root),
                  patch.object(Path, 'stat', side_effect=AssertionError('path was remapped')),
                  patch.object(Path, 'read_bytes', side_effect=AssertionError('path was remapped'))):
                self.assertEqual(backup.collect(), [(Path('config.json'), b'{"setting":true}', 0o111)])

    def test_local_source_still_passes_through_credential_scanner(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'example.py').write_text('password = ' + repr('example-placeholder-value'))
            with patch.object(backup, 'ROOT', root):
                with self.assertRaisesRegex(RuntimeError, 'Possible embedded credential'):
                    backup.collect()
