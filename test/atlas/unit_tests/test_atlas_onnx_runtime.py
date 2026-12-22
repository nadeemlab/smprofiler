"""Check that onnxruntime is only loaded with its telemetry disabled."""
import subprocess
import sys

SET = 'import os, smprofiler.atlas.onnx_runtime; assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"'
OVERRIDE = 'import os; os.environ["ORT_DISABLE_TELEMETRY"] = "0"; ' + SET
TOO_LATE = 'import os; os.environ["ORT_DISABLE_TELEMETRY"] = "1"; import onnxruntime; import smprofiler.atlas.onnx_runtime'


def _succeeds(code: str) -> bool:
    return subprocess.run([sys.executable, '-c', code], capture_output=True).returncode == 0


def main():
    assert _succeeds(SET)
    assert _succeeds(OVERRIDE)
    assert not _succeeds(TOO_LATE)
    print('atlas onnxruntime telemetry disabled: OK')


if __name__ == '__main__':
    main()
