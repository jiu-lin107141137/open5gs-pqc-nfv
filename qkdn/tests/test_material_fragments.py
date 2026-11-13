import pytest
from distributed_qkdn.node.km.store import Store
from distributed_qkdn.node.km.material import consume


def test_tail_survives_restart_and_keeps_expiry(tmp_path):
    path=tmp_path/'km.db'
    store=Store(path,'A',{'AB':'B'})
    original=bytes(range(32))
    store.begin_round('AB','parent')
    store.ingest('AB','parent',original,{})
    store.prepare('AB','parent','B',store.proof('parent'))
    store.activate('AB','parent','B')
    expiry=store._row('parent')['expires']
    store.reserve('parent','first')
    with store.lock,store.db:assert consume(store,['parent'],128,'first')==original[:16]
    tail=store.db.execute("SELECT id FROM keys WHERE state='available'").fetchone()[0]
    store.close()
    store=Store(path,'A',{'AB':'B'})
    try:
        assert store._row('parent')['state']=='consumed'
        assert store._row(tail)['expires']==expiry
        assert store.pool_status('AB')['available_bits']==128
        store.reserve(tail,'second')
        with store.lock,store.db:assert consume(store,[tail],128,'second')==original[16:]
        assert store.pool_status('AB')['available_bits']==0
        with pytest.raises(ValueError):store.reserve('parent','replay')
        with pytest.raises(ValueError):store.reserve(tail,'replay')
    finally:store.close()


def test_failed_consumption_rolls_back_parent_and_tail(tmp_path):
    store=Store(tmp_path/'km.db','A',{'AB':'B'})
    try:
        store.begin_round('AB','parent')
        store.ingest('AB','parent',bytes(range(32)),{})
        store.prepare('AB','parent','B',store.proof('parent'))
        store.activate('AB','parent','B')
        store.reserve('parent','tx')
        with pytest.raises(ValueError),store.lock,store.db:
            consume(store,['parent','missing'],264,'tx')
        assert store._row('parent')['state']=='reserved'
        assert store.db.execute('SELECT count(*) FROM keys').fetchone()[0]==1
    finally:store.close()
