import io
path="backend/signals/entrymodels.py"
src=io.open(path,encoding="utf-8",newline="").read()
nl="\r\n" if "\r\n" in src else "\n"
i=src.index('"orb": EntryModel(')
print(src[i:i+520])
