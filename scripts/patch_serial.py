import io
p="backend/main.py"
src=io.open(p,encoding="utf-8",newline="").read()
src=src.replace(
 'for json_col in ("params_json", "seasonality_hourly_json", "seasonality_daily_json"):',
 'for json_col in ("params_json", "seasonality_hourly_json", "seasonality_daily_json",\n                     "seasonality_weekday_json", "equity_curve_json"):')
io.open(p,"w",encoding="utf-8",newline="").write(src)
import ast; ast.parse(io.open(p,encoding="utf-8").read()); print("serialiser patched, syntax OK")
