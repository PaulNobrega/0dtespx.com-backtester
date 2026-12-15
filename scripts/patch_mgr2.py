import ast
p="backend/optimizers/manager.py"
b=open(p,"rb").read()
old=(b"        if metrics.get('trade_count') in (None, 0) and trades:\r\r\n"
     b"            metrics['trade_count'] = len(trades)\r\r\n"
     b"\r\r\n"
     b"        return starlark_code, results_obj, metrics, trades")
new=(b"        if metrics.get('trade_count') in (None, 0) and trades:\r\r\n"
     b"            metrics['trade_count'] = len(trades)\r\r\n"
     b"\r\r\n"
     b"        # The platform already reports a per-session equity curve. Carry it\r\r\n"
     b"        # through so the run detail plots measured data; only fall back to\r\r\n"
     b"        # building one from the daily rows when the platform sent none.\r\r\n"
     b"        if not metrics.get('equity_curve'):\r\r\n"
     b"            curve = getattr(results_obj, 'equity_curve', None)\r\r\n"
     b"            if not curve:\r\r\n"
     b"                daily = getattr(results_obj, 'daily_pnls', None) or []\r\r\n"
     b"                if daily:\r\r\n"
     b"                    curve = [\r\r\n"
     b"                        {'date': d.get('date'),\r\r\n"
     b"                         'pnl': d.get('net_pnl', d.get('pnl', 0)),\r\r\n"
     b"                         'num_filled': int(d.get('num_filled') or 0)}\r\r\n"
     b"                        for d in daily\r\r\n"
     b"                    ]\r\r\n"
     b"            if curve:\r\r\n"
     b"                metrics['equity_curve'] = curve\r\r\n"
     b"\r\r\n"
     b"        return starlark_code, results_obj, metrics, trades")
print("occurrences:", b.count(old))
assert b.count(old)==1
open(p,"wb").write(b.replace(old,new))
ast.parse(open(p,encoding="utf-8").read())
print("patched + syntax OK")
