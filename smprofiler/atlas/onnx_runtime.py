"""
The only place where `onnxruntime` should be imported, to ensure that its telemetry is off.

Recent versions send usage data to Microsoft by default. The environment variable must be
set before the library is loaded, because the library's own `disable_telemetry_events`
does not prevent an initial event.
"""
import sys
from os import environ as os_environ

if 'onnxruntime' in sys.modules:
    raise ImportError('onnxruntime was imported before its telemetry could be disabled. Import it from smprofiler.atlas.onnx_runtime.')

os_environ['ORT_DISABLE_TELEMETRY'] = '1'

from onnxruntime import InferenceSession
from onnxruntime import SessionOptions
from onnxruntime import disable_telemetry_events

disable_telemetry_events()


def create_session(onnx_model: bytes | str) -> InferenceSession:
    """Session for a model given as ONNX bytes or a file path."""
    options = SessionOptions()
    ERROR_LEVEL = 3
    options.log_severity_level = ERROR_LEVEL
    return InferenceSession(onnx_model, sess_options=options)
