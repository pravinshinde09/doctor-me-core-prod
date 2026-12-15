"""Minimal in-memory stand-in for the Firestore client used by the backend.

Supports: collection/document paths, get/set(merge)/update, where() with
FieldFilter or (field, op, value), stream(), list_documents() (including
"phantom" parents), collections(), and batch().
"""
import copy
import itertools

_ids = itertools.count(1)

_OPS = {
    "==": lambda a, b: a == b,
    "<": lambda a, b: a is not None and a < b,
    "<=": lambda a, b: a is not None and a <= b,
    ">": lambda a, b: a is not None and a > b,
    ">=": lambda a, b: a is not None and a >= b,
}


class FakeDB:
    def __init__(self):
        self.docs = {}  # tuple(path) -> dict

    def collection(self, name):
        return FakeCollection(self, (name,))

    def batch(self):
        return FakeBatch()

    def recursive_delete(self, ref):
        """Delete a document/collection and everything below it (like the Admin SDK)."""
        prefix = tuple(ref.path.split("/"))
        for key in [k for k in self.docs if k[:len(prefix)] == prefix]:
            del self.docs[key]

    # test helpers
    def seed(self, path, data):
        self.docs[tuple(path.split("/"))] = copy.deepcopy(data)

    def read(self, path):
        d = self.docs.get(tuple(path.split("/")))
        return copy.deepcopy(d) if d is not None else None

    def paths(self, prefix):
        p = tuple(prefix.split("/"))
        return sorted("/".join(k) for k in self.docs if k[:len(p)] == p)


class FakeCollection:
    def __init__(self, db, path, filters=(), ordering=None, limit_count=None, cursor_values=None):
        self.db, self.path, self.filters = db, path, filters
        self.ordering = ordering
        self.limit_count = limit_count
        self.cursor_values = cursor_values
        self.id = path[-1]

    def document(self, doc_id=None):
        return FakeDocRef(self.db, self.path + (doc_id or f"auto{next(_ids)}",))

    def where(self, *args, filter=None):
        if filter is not None:
            f = (filter.field_path, filter.op_string, filter.value)
        else:
            f = tuple(args)
        return FakeCollection(self.db, self.path, self.filters + (f,), self.ordering,
                              self.limit_count, self.cursor_values)

    def order_by(self, field, direction="ASCENDING"):
        return FakeCollection(self.db, self.path, self.filters,
                              (field, direction), self.limit_count, self.cursor_values)

    def start_after(self, fields):
        return FakeCollection(self.db, self.path, self.filters, self.ordering,
                              self.limit_count, fields)

    def limit(self, count):
        return FakeCollection(self.db, self.path, self.filters, self.ordering,
                              count, self.cursor_values)

    def stream(self):
        n = len(self.path)
        rows = []
        for key in sorted(self.db.docs):
            if len(key) == n + 1 and key[:n] == self.path:
                data = self.db.docs[key]
                if all(_OPS[op](data.get(field), value) for field, op, value in self.filters):
                    rows.append((key, data))
        if self.ordering:
            field, direction = self.ordering
            rows.sort(key=lambda row: str(row[1].get(field) or ""), reverse=direction == "DESCENDING")
        if self.cursor_values:
            field, = self.cursor_values.keys()
            value = self.cursor_values[field]
            direction = self.ordering[1] if self.ordering else "ASCENDING"
            rows = [row for row in rows
                    if ((row[1].get(field) is not None and row[1].get(field) < value)
                        if direction == "DESCENDING"
                        else (row[1].get(field) is not None and row[1].get(field) > value))]
        if self.limit_count is not None:
            rows = rows[:self.limit_count]
        for key, data in rows:
            yield FakeSnapshot(FakeDocRef(self.db, key), data)

    def get(self):
        return list(self.stream())

    def list_documents(self):
        n = len(self.path)
        ids = sorted({k[n] for k in self.db.docs if len(k) > n and k[:n] == self.path})
        return [FakeDocRef(self.db, self.path + (i,)) for i in ids]


class FakeDocRef:
    def __init__(self, db, path):
        self.db, self._path = db, path
        self.id = path[-1]
        self.path = "/".join(path)

    def collection(self, name):
        return FakeCollection(self.db, self._path + (name,))

    def collections(self):
        n = len(self._path)
        names = sorted({k[n] for k in self.db.docs if len(k) > n + 1 and k[:n] == self._path})
        return [FakeCollection(self.db, self._path + (c,)) for c in names]

    def get(self):
        return FakeSnapshot(self, self.db.docs.get(self._path))

    def set(self, data, merge=False):
        if merge and self._path in self.db.docs:
            self.db.docs[self._path].update(copy.deepcopy(data))
        else:
            self.db.docs[self._path] = copy.deepcopy(data)

    def delete(self):
        self.db.docs.pop(self._path, None)

    def update(self, data):
        """Like Firestore: dotted keys ("medical.bmiCategory") update nested fields."""
        if self._path not in self.db.docs:
            raise KeyError(f"No document to update: {self.path}")
        doc = self.db.docs[self._path]
        for key, value in copy.deepcopy(data).items():
            *parents, leaf = key.split(".")
            target = doc
            for p in parents:
                target = target.setdefault(p, {})
            target[leaf] = value


class FakeSnapshot:
    def __init__(self, ref, data):
        self.reference, self.id = ref, ref.id
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return copy.deepcopy(self._data) if self._data is not None else None


class FakeBatch:
    def __init__(self):
        self.ops = []

    def set(self, ref, data, merge=False):
        self.ops.append(lambda: ref.set(data, merge=merge))

    def update(self, ref, data):
        self.ops.append(lambda: ref.update(data))

    def delete(self, ref):
        self.ops.append(lambda: ref.delete())

    def commit(self):
        for op in self.ops:
            op()
        self.ops = []
