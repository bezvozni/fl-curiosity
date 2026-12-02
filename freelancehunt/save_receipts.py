"""Optional acquisition receipts committed by each native entity saver.

The queue and the detailed schema remain separate databases. If a controller dies
after an entity commit, replaying its retained capture returns that commit's result.
Ordinary calls without an acquisition ID keep the existing append-only behavior.
"""

from hashlib import sha256
import json


class SaveReceipt:
    def __init__(self, db, acquisition_id, kind, payload):
        self.db, self.key, self.kind = db, acquisition_id, kind
        self.found, self.result = False, None
        if acquisition_id is None:
            return
        if not isinstance(acquisition_id, str) or not acquisition_id or len(acquisition_id) > 200:
            raise ValueError("invalid_acquisition_id")
        if not db.in_transaction:
            raise ValueError("receipt_requires_native_transaction")
        self.digest = sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        db.execute(
            "CREATE TABLE IF NOT EXISTS acquisition_receipts("
            "acquisition_id TEXT PRIMARY KEY, kind TEXT NOT NULL,"
            "payload_sha256 TEXT NOT NULL, result_json TEXT NOT NULL)"
        )
        row = db.execute(
            "SELECT kind,payload_sha256,result_json FROM acquisition_receipts "
            "WHERE acquisition_id=?",
            (acquisition_id,),
        ).fetchone()
        if row is not None:
            if (row[0], row[1]) != (kind, self.digest):
                raise ValueError("acquisition_payload_mismatch")
            self.found, self.result = True, json.loads(row[2])

    def save(self, result):
        if self.key is not None:
            self.db.execute(
                "INSERT INTO acquisition_receipts VALUES(?,?,?,?)",
                (self.key, self.kind, self.digest, json.dumps(result, ensure_ascii=False)),
            )
