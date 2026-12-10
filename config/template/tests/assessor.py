def assess(got,expected):
    if not isinstance(got,dict) or set(got)!=set(expected):return False
    for key,want in expected.items():
        row=got[key]
        if not isinstance(row,dict) or set(row)!=set(want):return False
        if row['distinct']!=want['distinct'] or row['lease_histogram']!=want['lease_histogram']:return False
        for name in ('always','sometimes'):
            v=row[name]
            if not isinstance(v,list) or any(type(x) is not int for x in v) or sorted(v)!=sorted(want[name]):return False
    return True


def explain(got,expected):
    """Which check failed, for the verifier log. Never include expected values."""
    if not isinstance(got,dict):return 'result is not a JSON object'
    if set(got)!=set(expected):return 'top-level keys differ from the required set'
    for key,want in expected.items():
        row=got[key]
        if not isinstance(row,dict) or set(row)!=set(want):return 'an entry does not have exactly the required fields'
        for name in ('distinct','lease_histogram','always','sometimes'):
            ok=row[name]==want[name] if name in ('distinct','lease_histogram') else (
                isinstance(row[name],list) and all(type(x) is int for x in row[name]) and sorted(row[name])==sorted(want[name]))
            if not ok:return 'field '+name+' is wrong in at least one entry'
    return 'result differs from the expected answer'
