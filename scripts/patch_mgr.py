old = (b"        if metrics.get('trade_count') in (None, 0) and trades:\r\n"
       b"            metrics['trade_count'] = len(trades)\r\n"
       b"\r\n"
       b"        return starlark_code, results_obj, metrics, trades")
new = (b"        if metrics.get('trade_count') in (None, 0) and trades:\r\n"
       b"            metrics['trade_count'] = len(trades)\r\n"
       b"\r\n"
       b"        # The platform already reports a per-session equity curve. Carry it\r\n"
       b"        # through so the run detail plots measured data; only fall back to\r\n"
       b"        # building one from the daily rows when the platform sent none.\r\n"
       b"        if not metrics.get('equity_curve'):\r\n"
       b"            curve = getattr(results_obj, 'equity_curve', None)\r\n"
       b"            if not curve:\r\n"
       b"                daily = getattr(results_obj, 'daily_pnls', None) or []\r\n"
       b"                if daily:\r\n"
       b"                    curve = [\r\n"
       b"                        {'date': d.get('date'),\r\n"
       b"                         'pnl': d.get('net_pnl', d.get('pnl', 0)),\r\n"
       b"                         'num_filled': int(d.get('num_filled') or 0)}\r\n"
       b"                        for d in daily\r\n"
       b"                    ]\r\n"
       b"            if curve:\r\n"
       b"                metrics['equity_curve'] = curve\r\n"
       b"\r\n"
       b"        return starlark_code, results_obj, metrics, trades")
p="backend/optimizers/manager.py"
b=open(p,"rb").read()
print("occurrences:", b.count(old))
assert b.count(old)==1
open(p,"wb").write(b.replace(old,new))
print("patched")
