"""Redlist service: stores a small in-memory list of entries."""
from __future__ import annotations


class RedlistService:
    def __init__(self):
        self.entries = {}

    def list(self):
        return list(self.entries.values())

    def add(self, item: dict):
        item_id = str(len(self.entries) + 1)
        entry = {"id": item_id, **item}
        self.entries[item_id] = entry
        return entry

    def remove(self, item_id: str):
        return self.entries.pop(str(item_id), None)


redlist_service = RedlistService()
