"""
graceful_shutdown.py — Clean Shutdown Handler
"""
import asyncio
import logging
log = logging.getLogger("shutdown")


async def graceful_shutdown(save_fn=None, mt5_module=None):
    """
    يغلق البوت بشكل نظيف:
    1. يحفظ الـ state
    2. يغلق MT5
    3. يلغي الـ tasks
    """
    log.info("🛑 Graceful shutdown initiated...")

    # Save state
    if save_fn:
        try:
            save_fn()
            log.info("💾 State saved")
        except Exception as e:
            log.exception(f"State save failed: {e}")

    # Cancel all tasks
    tasks = [t for t in asyncio.all_tasks()
             if t is not asyncio.current_task()]
    if tasks:
        log.info(f"⏹️ Cancelling {len(tasks)} tasks...")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # Shutdown MT5
    if mt5_module:
        try:
            mt5_module.shutdown()
            log.info("✅ MT5 shutdown complete")
        except Exception as e:
            log.exception(f"MT5 shutdown error: {e}")

    log.info("✅ Graceful shutdown complete")
