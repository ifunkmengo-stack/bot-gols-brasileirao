"""Schedule edits independently of new messages in the single Telegram sender."""
import ast


class EditRetries:
    def __init__(self):
        self.pending = {}

    def retain(self, ids):
        self.pending = {msg: entry for msg, entry in self.pending.items() if msg in ids}

    def ready(self, msg, now):
        return msg not in self.pending or now >= self.pending[msg][0]

    def due(self, now):
        return any(now >= deadline for deadline, _ in self.pending.values())

    def defer(self, msg, now, retry_after=0):
        previous_delay = self.pending.get(msg, (0, 0))[1]
        delay = min(60, max(5, 2 * previous_delay))
        self.pending[msg] = now + max(delay, retry_after), delay

    def forget(self, msg):
        self.pending.pop(msg, None)


def order(rows, alerts):
    def priority(row):
        if row["msg"] is not None:
            return 3
        if "kind" not in row.keys():
            return 1
        return 0 if row["kind"] == "penalty" else 2

    # Sorting is stable, so new goals retain the query's event order.
    return sorted([*rows, *alerts], key=priority)


def replace_once(source, replacements):
    for old, new in replacements:
        if source.count(old) != 1:
            raise ValueError("Versão incompatível com a fila de edições: " + old.splitlines()[0])
        source = source.replace(old, new, 1)
    return source


def apply(source):
    # Applied after integrar.apply's existing receipt and penalty patches.
    old_order = ('    urgent = [r for r in alerts if r["kind"] == "penalty" and r["msg"] is None]\n'
                 '    other = [r for r in alerts if r["kind"] != "penalty" or r["msg"] is not None]\n'
                 '    for row in [*urgent, *rows, *other]:')
    replacements = [
        ('def deliver(db, tg, chat):',
         'def deliver(db, tg, chat, edit_retries=None):\n'
         '    from telegram_fila import EditRetries, order\n'
         '    if edit_retries is None:\n        edit_retries = EditRetries()'),
        (old_order,
         '    edit_retries.retain({r["msg"] for r in [*rows, *alerts] if r["msg"] is not None})\n'
         '    edited = False\n'
         '    for row in order(rows, alerts):'),
        ('        if row["sent"] == text:\n            continue',
         '        if row["sent"] == text:\n            edit_retries.forget(row["msg"])\n            continue'),
        ('            else:\n                tg.call("editMessageText",chat_id=chat,message_id=msg,text=text)',
         '            else:\n'
         '                if not edit_retries.ready(msg, time.time()):\n                    continue\n'
         '                if edited:\n                    return True\n'
         '                edited = True\n'
         '                tg.call("editMessageText",chat_id=chat,message_id=msg,text=text)'),
        ('        except ApiError as exc:\n            if not (msg is not None and exc.code==400',
         '        except ApiError as exc:\n'
         '            if msg is not None and (exc.code == 0 or 500 <= exc.code < 600):\n'
         '                edit_retries.defer(msg, time.time(), exc.retry)\n'
         '                LOG.warning("Edição da mensagem %s adiada: %s", msg, exc)\n'
         '                continue\n'
         '            if not (msg is not None and exc.code==400'),
        ('        with db:\n            db.execute(f"UPDATE {table} SET msg=?,sent=?,uncertain=0',
         '        edit_retries.forget(msg)\n'
         '        with db:\n            db.execute(f"UPDATE {table} SET msg=?,sent=?,uncertain=0'),
    ]
    source = apply_monitor(replace_once(source, replacements))
    ast.parse(source)
    return source


def apply_monitor(source):
    return replace_once(source, [
        ('    delivery_pending = False\n    batch_size = 0',
         '    from telegram_fila import EditRetries\n'
         '    edit_retries = EditRetries()\n'
         '    # O banco pode ter gols pendentes desde antes do reinício.\n'
         '    delivery_pending = True\n    batch_size = 0'),
        ('if (delivery_pending or retry) and now>=retry:',
         'if (delivery_pending or retry or edit_retries.due(now)) and now>=retry:'),
        ('delivery_pending = deliver(db,tg,chat)', 'delivery_pending = deliver(db,tg,chat,edit_retries)'),
    ])
