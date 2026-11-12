"""短指令委派到既有服務入口，共用原設定與登入程式。"""
from pathlib import Path
from importlib import import_module
import sys


def _run(service):
    directory = Path(__file__).resolve().parents[1] / 'services/fdc'
    sys.path.insert(0, str(directory))
    import_module(service).main()


def sso():
    _run('sso_test')


def monitor():
    _run('monitor')
