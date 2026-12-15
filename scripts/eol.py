b=open("backend/optimizers/manager.py","rb").read()
print("CRLF count", b.count(b"\r\n"), "bare LF", b.count(b"\n")-b.count(b"\r\n"), "CRCRLF", b.count(b"\r\r\n"), "len", len(b))
b2=open("backend/database.py","rb").read()
print("database: CRLF", b2.count(b"\r\n"), "bare LF", b2.count(b"\n")-b2.count(b"\r\n"), "CRCRLF", b2.count(b"\r\r\n"))
