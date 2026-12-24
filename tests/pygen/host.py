"""A program with tasks inside asyncio: host.py module.py [argument ...] < stdin.  Prints its
output, its status, whether a coroutine beside it went on, and that no OS thread was made."""
import asyncio
import importlib.util
import sys
import threading

spec = importlib.util.spec_from_file_location("program", sys.argv[1])
program = importlib.util.module_from_spec(spec)
spec.loader.exec_module(program)
ticks = 0


async def beside():
    global ticks
    while True:
        await asyncio.sleep(0.02)
        ticks += 1


async def main():
    t = asyncio.create_task(beside())
    status = await program._run_async(sys.argv[1:])
    print(f"status {status}, beside {ticks > 10}, OS threads {threading.active_count()}")
    t.cancel()

asyncio.run(main())
