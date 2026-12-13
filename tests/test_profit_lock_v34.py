import os, sys
os.environ.setdefault('TELEGRAM_API_ID','12345')
os.environ.setdefault('TELEGRAM_API_HASH','testhash')
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(1, os.path.dirname(os.path.dirname(__file__)))
import core_bot as cb

def test_trigger_and_minimum():
    assert cb._profit_lock_target_usd(1.24) == 0.0
    assert cb._profit_lock_target_usd(1.25) == 1.0
    assert cb._profit_lock_target_usd(2.0) == 1.4

def test_progressive_ratios():
    assert cb._profit_lock_target_usd(4.0) == 2.8
    assert cb._profit_lock_target_usd(8.0) == 6.0
    assert cb._profit_lock_target_usd(15.0) == 12.0

def test_price_conversion_buy_sell():
    assert cb._profit_usd_to_price(4100, True, 1.0, 0.01, 1.0, 0.01, 2) == 4101.0
    assert cb._profit_usd_to_price(4100, False, 1.0, 0.01, 1.0, 0.01, 2) == 4099.0

def test_invalid_symbol_math_is_safe():
    assert cb._profit_usd_to_price(4100, True, 1, 0, 1, .01, 2) is None
    assert cb._profit_usd_to_price(4100, True, 1, .01, 0, .01, 2) is None
    assert cb._profit_lock_target_usd(None) == 0.0
