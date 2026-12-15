import io
p="backend/main.py"
src=io.open(p,encoding="utf-8",newline="").read()
n=src.count('seasonality_weekday=r["seasonality_weekday_json"],')
print("occurrences:",n)
src=src.replace('seasonality_weekday=r["seasonality_weekday_json"],',
                'seasonality_weekday=r["seasonality_weekday_json"],\n                 equity_curve=r.get("equity_curve_json"),')
io.open(p,"w",encoding="utf-8",newline="").write(src)
print("patched main.py")
import ast; ast.parse(io.open(p,encoding="utf-8").read()); print("syntax OK")
