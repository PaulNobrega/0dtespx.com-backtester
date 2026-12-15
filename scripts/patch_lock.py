import ast, io
p="backend/optimizers/manager.py"
src=io.open(p,encoding="utf-8",newline="").read()
old = ("        except asyncio.CancelledError:\n"
       "            self.db.update_sweep_batch_status(batch_id, \"cancelled\")\n"
       "            raise\n")
new = ("        except asyncio.CancelledError:\n"
       "            self.db.update_sweep_batch_status(batch_id, \"cancelled\")\n"
       "            # Release the serialisation lock before propagating so the next\n"
       "            # queued batch is not left blocked behind a cancelled sweep.\n"
       "            if self._run_lock.locked():\n"
       "                self._run_lock.release()\n"
       "            raise\n")
print("occ:", src.count(old))
assert src.count(old)==1
src=src.replace(old,new)
io.open(p,"w",encoding="utf-8",newline="").write(src)
ast.parse(io.open(p,encoding="utf-8").read())
print("patched + syntax OK")
