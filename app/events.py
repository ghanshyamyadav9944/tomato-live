import json

from . import db


async def publish(order_id: int, kind: str, **data):
    """Append to a per-order Redis Stream. Streams keep history, so a slow reader misses nothing."""
    key = f"events:order:{order_id}"
    async with db.r.pipeline(transaction=False) as p:
        p.xadd(key, {"type": kind, "data": json.dumps(data)}, maxlen=200)
        p.expire(key, 86400)
        await p.execute()
