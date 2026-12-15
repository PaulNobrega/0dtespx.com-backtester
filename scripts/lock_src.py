import io
p="backend/optimizers/manager.py"
src=io.open(p,encoding="utf-8",newline="").read()
i=src.index("if self._run_lock.locked():")
print(src[i-900:i+200].replace("\r\r",""))
