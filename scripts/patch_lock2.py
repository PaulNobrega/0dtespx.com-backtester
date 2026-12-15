import ast
p="backend/optimizers/manager.py"
b=open(p,"rb").read()
old=(b'        except asyncio.CancelledError:\r\r\r\r\n'
     b'            self.db.update_sweep_batch_status(batch_id, "cancelled")\r\r\r\r\n'
     b'            raise\r\r\r\r\n')
new=(b'        except asyncio.CancelledError:\r\r\r\r\n'
     b'            self.db.update_sweep_batch_status(batch_id, "cancelled")\r\r\r\r\n'
     b'            # Release the serialisation lock before propagating so the next\r\r\r\r\n'
     b'            # queued batch is not left blocked behind a cancelled sweep.\r\r\r\r\n'
     b'            if self._run_lock.locked():\r\r\r\r\n'
     b'                self._run_lock.release()\r\r\r\r\n'
     b'            raise\r\r\r\r\n')
print("occ:", b.count(old))
assert b.count(old)==1
open(p,"wb").write(b.replace(old,new))
ast.parse(open(p,encoding="utf-8").read())
print("patched + syntax OK")
