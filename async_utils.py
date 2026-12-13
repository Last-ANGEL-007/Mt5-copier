"""
async_utils.py — Safe Sleep Utilities
القاعدة:
  داخل async → await async_sleep(5)
  داخل sync  → sync_sleep(5)
"""
import asyncio
import time


async def async_sleep(seconds: float):
    """داخل async context فقط"""
    await asyncio.sleep(seconds)


# backward compat alias
safe_sleep = async_sleep


def sync_sleep(seconds: float):
    """داخل sync/thread context فقط"""
    time.sleep(seconds)
