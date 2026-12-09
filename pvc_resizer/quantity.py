"""Parse and format Kubernetes storage quantities ("20Gi", "500M", "1.5Ti", "1073741824")."""
from decimal import Decimal, InvalidOperation

_BINARY = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60}
_DECIMAL = {"k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "P": 10**15, "E": 10**18}

GI = 2**30


def to_bytes(quantity: str) -> int:
    """Return the number of bytes in a Kubernetes quantity string."""
    q = str(quantity).strip()
    if not q:
        raise ValueError("empty quantity")
    for suffix, mult in list(_BINARY.items()) + list(_DECIMAL.items()):
        if q.endswith(suffix):
            number = q[: -len(suffix)]
            break
    else:
        number, mult = q, 1
    try:
        value = Decimal(number)
    except InvalidOperation as exc:
        raise ValueError(f"not a quantity: {quantity!r}") from exc
    if value < 0:
        raise ValueError(f"negative quantity: {quantity!r}")
    return int(value * mult)


def to_gi(n_bytes: int) -> str:
    """Format bytes as a whole number of GiB, rounded up, which every CSI driver accepts."""
    gib = -(-n_bytes // GI)  # ceiling division
    return f"{gib}Gi"
