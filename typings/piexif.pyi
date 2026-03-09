from typing import Any, Dict

def load(input_data: bytes) -> Dict[str, Any]: ...

def dump(exif_dict: Any) -> bytes: ...

TAGS: Dict[str, Dict[int, Dict[str, Any]]]
