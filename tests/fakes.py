from __future__ import annotations

from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

_MISSING = object()


@dataclass
class FakeInsertOneResult:
    inserted_id: Any


@dataclass
class FakeUpdateResult:
    modified_count: int
    upserted_id: Any = None
    matched_count: int = 0
    upserted_count: int = 0


class FakeCursor:
    def __init__(self, documents: Iterable[dict[str, Any]]):
        self._documents = [deepcopy(document) for document in documents]

    def sort(self, field: str, direction: int) -> FakeCursor:
        reverse = direction < 0
        self._documents.sort(
            key=lambda document: _sort_key(_get_value(document, field)), reverse=reverse
        )
        return self

    def skip(self, count: int) -> FakeCursor:
        self._documents = self._documents[count:]
        return self

    def limit(self, count: int) -> FakeCursor:
        self._documents = self._documents[:count]
        return self

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(deepcopy(self._documents))


class FakeCollection:
    def __init__(self, documents: Iterable[dict[str, Any]] | None = None):
        self._documents = [deepcopy(document) for document in (documents or [])]
        self.created_indexes: list[dict[str, Any]] = []

    def create_index(self, keys: list[tuple[str, int]], unique: bool = False) -> str:
        self.created_indexes.append({"keys": list(keys), "unique": unique})
        return f"index_{len(self.created_indexes)}"

    def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        for document in self._documents:
            if _matches_query(document, query):
                return deepcopy(document)
        return None

    def insert_one(self, document: dict[str, Any]) -> FakeInsertOneResult:
        stored = deepcopy(document)
        self._documents.append(stored)
        inserted_id = stored.get("_id", stored.get("setup_id", len(self._documents)))
        return FakeInsertOneResult(inserted_id=inserted_id)

    def update_one(
        self, query: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> FakeUpdateResult:
        for document in self._documents:
            if _matches_query(document, query):
                _apply_update(document, update, is_upsert=False)
                return FakeUpdateResult(
                    modified_count=1, matched_count=1, upserted_count=0
                )

        # No matching document found
        if upsert:
            # Create a new document from the query + update operations
            new_doc = deepcopy(query)
            _apply_update(new_doc, update, is_upsert=True)
            if "_id" not in new_doc:
                new_doc["_id"] = new_doc.get("setup_id", len(self._documents))
            self._documents.append(new_doc)
            return FakeUpdateResult(
                modified_count=0,
                matched_count=0,
                upserted_count=1,
                upserted_id=new_doc["_id"],
            )

        return FakeUpdateResult(modified_count=0, matched_count=0, upserted_count=0)

    def update_many(
        self, query: dict[str, Any], update: dict[str, Any]
    ) -> FakeUpdateResult:
        modified_count = 0
        for document in self._documents:
            if _matches_query(document, query):
                _apply_update(document, update, is_upsert=False)
                modified_count += 1
        return FakeUpdateResult(
            modified_count=modified_count,
            matched_count=modified_count,
            upserted_count=0,
        )

    def find(self, query: dict[str, Any]) -> FakeCursor:
        return FakeCursor(
            document for document in self._documents if _matches_query(document, query)
        )

    def count_documents(self, query: dict[str, Any]) -> int:
        return sum(1 for document in self._documents if _matches_query(document, query))

    def aggregate(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        documents: list[dict[str, Any]] = [
            deepcopy(document) for document in self._documents
        ]

        for stage in pipeline:
            if "$group" in stage:
                documents = _group_documents(documents, stage["$group"])
                continue
            if "$sort" in stage:
                field, direction = next(iter(stage["$sort"].items()))
                documents.sort(
                    key=lambda document: _sort_key(document.get(field)),
                    reverse=direction < 0,
                )
                continue
            if "$limit" in stage:
                documents = documents[: stage["$limit"]]
                continue
            raise NotImplementedError(f"Unsupported aggregate stage: {stage}")

        return documents


def _group_documents(
    documents: list[dict[str, Any]], group_stage: dict[str, Any]
) -> list[dict[str, Any]]:
    group_id = group_stage.get("_id")
    if not isinstance(group_id, str) or not group_id.startswith("$"):
        raise NotImplementedError(f"Unsupported group key: {group_id}")

    accumulator = group_stage.get("count")
    if accumulator != {"$sum": 1}:
        raise NotImplementedError(f"Unsupported group accumulator: {accumulator}")

    counts: dict[Any, int] = {}
    for document in documents:
        key = _get_value(document, group_id[1:])
        if key is _MISSING:
            key = None
        counts[key] = counts.get(key, 0) + 1

    return [{"_id": key, "count": count} for key, count in counts.items()]


def _matches_query(document: dict[str, Any], query: dict[str, Any]) -> bool:
    for field, expected in query.items():
        actual = _get_value(document, field)

        if isinstance(expected, dict) and all(
            str(key).startswith("$") for key in expected
        ):
            if not _matches_operator_query(actual, expected):
                return False
            continue

        if actual is _MISSING or actual != expected:
            return False

    return True


def _matches_operator_query(actual: Any, operators: dict[str, Any]) -> bool:
    if actual is _MISSING:
        return False

    for operator, expected in operators.items():
        if operator == "$gte" and not actual >= expected:
            return False
        elif operator == "$lt" and not actual < expected:
            return False
        elif operator == "$in" and actual not in expected:
            return False
        elif operator == "$nin" and actual in expected:
            return False
        elif operator not in {"$gte", "$lt", "$in", "$nin"}:
            raise NotImplementedError(f"Unsupported query operator: {operator}")

    return True


def _apply_update(
    document: dict[str, Any], update: dict[str, Any], is_upsert: bool = False
) -> None:
    for operator, fields in update.items():
        if operator == "$set":
            for field, value in fields.items():
                _set_value(document, field, value)
            continue

        if operator == "$setOnInsert":
            # Only apply $setOnInsert if this is a new document (upsert)
            if is_upsert:
                for field, value in fields.items():
                    _set_value(document, field, value)
            continue

        if operator == "$push":
            for field, value in fields.items():
                current = _get_value(document, field)
                if current is _MISSING:
                    _set_value(document, field, [deepcopy(value)])
                else:
                    current.append(deepcopy(value))
            continue

        if operator == "$addToSet":
            for field, value in fields.items():
                current = _get_value(document, field)
                if current is _MISSING:
                    _set_value(document, field, [deepcopy(value)])
                elif value not in current:
                    current.append(deepcopy(value))
            continue

        raise NotImplementedError(f"Unsupported update operator: {operator}")


def _get_value(document: dict[str, Any], dotted_field: str) -> Any:
    current: Any = document
    for part in dotted_field.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _set_value(document: dict[str, Any], dotted_field: str, value: Any) -> None:
    current: dict[str, Any] = document
    parts = dotted_field.split(".")
    for part in parts[:-1]:
        next_value = current.get(part)
        if not isinstance(next_value, dict):
            next_value = {}
            current[part] = next_value
        current = next_value
    current[parts[-1]] = deepcopy(value)


def _sort_key(value: Any) -> tuple[bool, Any]:
    return (value is _MISSING, value)
