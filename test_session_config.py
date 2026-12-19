"""Exercise just the real Flask startup settings in isolation, with no app imports."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch


class SessionConfig(TestCase):
    def start(self, value):
        program = ast.parse(Path(__file__).with_name('app.py').read_text())
        start = next(i for i, node in enumerate(program.body) if isinstance(node, ast.Assign)
                     and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'app')
        stop = next(i for i, node in enumerate(program.body) if isinstance(node, ast.Assign)
                    and isinstance(node.targets[0], ast.Subscript))
        code = compile(ast.Module(body=program.body[start+1:stop], type_ignores=[]), 'app.py', 'exec')
        app = SimpleNamespace(config={})
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            if value is not None:
                file = Path(tmp) / 'fixture'
                file.write_text(value)
                os.environ['IMAGE_CONVERTER_SECRET_KEY_FILE'] = str(file)
            exec(code, {'app': app, 'os': os})
        return app

    def test_missing_and_short_fail(self):
        for value in (None, '', ' ' * 32, 'x' * 31 + '\n'):
            with self.subTest(length=len(value or '')), self.assertRaises(RuntimeError):
                self.start(value)

    def test_valid_file_and_cookie_policy(self):
        app = self.start('x' * 32 + '\n')
        self.assertEqual(app.secret_key, 'x' * 32)
        self.assertEqual(app.config, dict(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                                          SESSION_COOKIE_SAMESITE='Lax'))


if __name__ == '__main__':
    main()
