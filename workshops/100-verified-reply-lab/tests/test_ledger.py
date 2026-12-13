import threading

from verified_reply.ledger import Ledger


def test_records_round_trip_through_a_file_database(tmp_path):
    path = tmp_path / "ledger" / "vrl.sqlite"
    ledger = Ledger(path)
    vid = ledger.add_verification(persona="p", case_id="c", plan={"claims": ["x"]},
                                  result={"decision": "VERIFIED"})
    ledger.add_envelope({"envelope_id": "env-1", "verification_id": vid, "persona": "p",
                         "draft_hash": "sha256:00"})
    ledger.close()

    reopened = Ledger(path)
    record = reopened.get_verification(vid)
    assert vid.startswith("ver-") and len(vid) == 16
    assert record["plan"] == {"claims": ["x"]} and record["result"]["decision"] == "VERIFIED"
    assert record["created_at"].endswith("Z")
    assert reopened.get_envelope("env-1")["draft_hash"] == "sha256:00"
    assert reopened.get_verification("ver-missing") is None
    assert reopened.get_envelope("env-missing") is None


def test_concurrent_writes_are_serialized():
    ledger = Ledger()
    ids: list[str] = []

    def work():
        for _ in range(20):
            ids.append(ledger.add_verification(persona="p", case_id="c", plan={}, result={}))

    threads = [threading.Thread(target=work) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(ids)) == 100
    assert all(ledger.get_verification(i) is not None for i in ids)
