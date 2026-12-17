"""One-off benchmark. Only generated audio, no access to Telegram messages."""
import asyncio
import base64
import json
import logging
from pathlib import Path
import time

log = logging.getLogger(__name__)


async def run(pool, transcribe, normalize, parse, minor):
    samples = json.loads(Path(__file__).with_name("speech_samples.json").read_text())
    if len(samples) != 20:
        raise ValueError("Invalid benchmark size")
    claimed = await pool.fetchval("""INSERT INTO bot_migrations(name)
        VALUES('voice_benchmark_dec18_20') ON CONFLICT DO NOTHING RETURNING name""")
    if not claimed:
        return
    log.info("Benchmark start 20 synthetic clips")
    gate = asyncio.Semaphore(2)

    async def case(i, expected, raw):
        async with gate:
            started = time.monotonic()
            try:
                text, _ = await transcribe(base64.b64decode(raw), fallback=False)
                value = parse(normalize(text)) if text else None
                actual = minor(value) if value is not None else None
                code = "ok" if actual == expected else "wrong" if actual else "ambiguous" if text else "empty"
                if code in ("wrong", "ambiguous"):
                    log.info("Benchmark synthetic %d: %s", i, text[:100])
            except Exception as exc:
                code = type(exc).__name__
            ms = round((time.monotonic() - started) * 1000)
            log.info("Benchmark case=%d status=%s ms=%d", i, code, ms)
            await asyncio.sleep(.65)
            return code, ms

    results = await asyncio.gather(*(case(i, *clip) for i, clip in enumerate(samples, 1)))
    codes, times = zip(*results)
    log.info("Benchmark result ok=%d wrong=%d empty=%d ambiguous=%d p95_ms=%d",
             codes.count("ok"), codes.count("wrong"), codes.count("empty"),
             codes.count("ambiguous"), sorted(times)[18])
