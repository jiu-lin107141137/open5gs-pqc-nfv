"""Whole-row reservation with deterministic, durable preservation of unused bytes."""
import json
import uuid


def select(rows, bits):
    chosen=[]
    total=0
    for row in rows:
        chosen.append(row)
        total+=row['bits']
        if total>=bits:return chosen
    return None


def consume(store, ids, bits, transaction):
    """Caller owns store lock/transaction; reservations and tails change atomically."""
    material=[]
    remaining=bits//8
    for ident in ids:
        row=store._row(ident)
        if row['state']!='reserved' or row['reservation']!=transaction or row['expires']<=store.clock():
            raise ValueError('material reservation unavailable')
        take=min(remaining,len(row['material']))
        if take<=0:raise ValueError('excess material selection')
        material.append(row['material'][:take])
        tail=row['material'][take:]
        # Lifecycle bit totals count only the consumed range, not the preserved tail.
        store.db.execute('UPDATE keys SET bits=? WHERE id=?',(take*8,ident))
        store._transition(ident,'consumed')
        if tail:
            child=str(uuid.uuid5(uuid.NAMESPACE_URL,'qkdn-fragment:'+ident+':'+str(take*8)))
            # A collision/replay must fail the entire transaction, never revive a tail.
            store.db.execute('INSERT INTO rounds VALUES (?,?)',(child,row['link']))
            store.db.execute('INSERT INTO keys VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (child,row['link'],row['peer'],tail,len(tail)*8,
                 json.dumps({'parent':ident,'offset_bits':take*8}),row['created'],row['expires'],
                 'available',None,None))
            store.db.execute('INSERT INTO events(id,state,recorded) VALUES (?,?,?)',(child,'available',store.clock()))
        remaining-=take
    if remaining:raise ValueError('insufficient reserved material')
    return b''.join(material)
