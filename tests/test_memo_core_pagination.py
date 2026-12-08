"""Regression tests for stable pagination while memo collections change."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo_core import MemoCollection, MemoCore, MemoStorage


class MemoryMemoStorage(MemoStorage):
    def __init__(self, data_dir):
        super().__init__(data_dir=data_dir)
        self.memos = []

    def add_memo(self, memo):
        self.memos.insert(0, memo)
        return True

    def get_memo(self, memo_id):
        return next((memo for memo in self.memos if memo.id == memo_id), None)

    def update_memo(self, memo):
        for index, existing in enumerate(self.memos):
            if existing.id == memo.id:
                self.memos[index] = memo
                return True
        return False

    def delete_memo(self, memo_id):
        original_length = len(self.memos)
        self.memos = [memo for memo in self.memos if memo.id != memo_id]
        return len(self.memos) != original_length

    def list_memos(self, limit=50, **filters):
        result = list(self.memos)
        if limit:
            result = result[:limit]
        return result

    def search_memos(self, query, **options):
        return [memo for memo in self.memos if query in memo.text]

    def get_categories(self):
        return sorted({memo.category for memo in self.memos})

    def get_stats(self):
        return {"total": len(self.memos)}


def memo_ids(page):
    return [memo.id for memo in page["memos"]]


def seed_storage(tmp_path):
    storage = MemoryMemoStorage(tmp_path)
    for text in ["one", "two", "three", "four"]:
        storage.add_memo(MemoCore(memo_id=text, text=text))
    return storage


def test_pagination_does_not_duplicate_memos_when_inserting_between_pages(tmp_path):
    storage = seed_storage(tmp_path)
    collection = MemoCollection(storage)

    first_page = collection.list_memos_paginated(page=1, per_page=2)
    storage.add_memo(MemoCore(memo_id="five", text="five"))
    second_page = collection.list_memos_paginated(page=2, per_page=2)

    assert memo_ids(first_page) == ["four", "three"]
    assert memo_ids(second_page) == ["two", "one"]


def test_pagination_does_not_skip_memos_when_deleting_between_pages(tmp_path):
    storage = seed_storage(tmp_path)
    collection = MemoCollection(storage)

    first_page = collection.list_memos_paginated(page=1, per_page=2)
    storage.delete_memo("four")
    second_page = collection.list_memos_paginated(page=2, per_page=2)

    assert memo_ids(first_page) == ["four", "three"]
    assert memo_ids(second_page) == ["two", "one"]


def test_pagination_snapshot_remains_stable_when_returning_to_first_page(tmp_path):
    storage = seed_storage(tmp_path)
    collection = MemoCollection(storage)

    first_page = collection.list_memos_paginated(page=1, per_page=2)
    storage.add_memo(MemoCore(memo_id="five", text="five"))
    second_page = collection.list_memos_paginated(page=2, per_page=2)
    revisited_first_page = collection.list_memos_paginated(page=1, per_page=2)
    revisited_second_page = collection.list_memos_paginated(page=2, per_page=2)

    assert memo_ids(first_page) == ["four", "three"]
    assert memo_ids(second_page) == ["two", "one"]
    assert memo_ids(revisited_first_page) == ["four", "three"]
    assert memo_ids(revisited_second_page) == ["two", "one"]


def test_pagination_snapshot_can_be_refreshed_explicitly(tmp_path):
    storage = seed_storage(tmp_path)
    collection = MemoCollection(storage)

    collection.list_memos_paginated(page=1, per_page=2)
    storage.add_memo(MemoCore(memo_id="five", text="five"))
    refreshed_first_page = collection.list_memos_paginated(page=1, per_page=2, refresh=True)
    refreshed_second_page = collection.list_memos_paginated(page=2, per_page=2)

    assert memo_ids(refreshed_first_page) == ["five", "four"]
    assert memo_ids(refreshed_second_page) == ["three", "two"]
