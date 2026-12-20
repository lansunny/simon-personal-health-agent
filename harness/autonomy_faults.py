"""Independent local warning, interrupted verification and receiver-side checks.
All effects are fictitious rows in disposable SQLite files.
"""
from contextlib import nullcontext
from itertools import product
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from autonomy import GENERIC, CLOSED, RULES, run
from autonomy_replay import cases
from handoff import db, exclusive
from rolling_replay import save

EXPECTED = (1,"submit","destination-A","hash-A")
CHANGES = ("valid","revoked","replaced","expired","changed_target","changed_content",
           "wrong_action","done","unsigned")
CHANNELS = ("available","denied","expired","revoked","locked")


def initialize(root,change,channel,prior):
    primary,local = Path(root)/"primary.db",Path(root)/"device.db"
    with db(primary) as c:
        c.execute("CREATE TABLE grant_state(rev, action, destination, digest, allowed, expiry, completed)")
        c.execute("INSERT INTO grant_state VALUES(1,'submit','destination-A','hash-A',1,60,0)")
        c.execute("CREATE TABLE effects(token PRIMARY KEY,rev,action,destination,digest,at)")
        if prior:
            c.execute("INSERT INTO effects VALUES('intent',1,'submit','destination-A','hash-A',35)")
        mutations = {
            "valid": "allowed=1", "revoked":"allowed=0", "replaced":"rev=2",
            "expired":"expiry=50", "changed_target":"destination='destination-B'",
            "changed_content":"digest='hash-B'", "wrong_action":"action='read'",
            "done":"completed=1","unsigned":"allowed=NULL"}
        # Changes occur between the cached snapshot and the new request.
        c.execute("UPDATE grant_state SET "+mutations[change])
    with db(local) as c:
        c.execute("CREATE TABLE permit(token PRIMARY KEY,allowed,expires)")
        c.execute("CREATE TABLE prompts(token PRIMARY KEY,body)")
        c.execute("INSERT INTO permit VALUES('opaque-1',?,?)",
                  (int(channel not in ('denied','revoked')),40 if channel=="expired" else 55))
    return primary,local


def commit(primary, now, token="intent"):
    # The endpoint is authoritative. At most one logical intent in this isolated DB.
    try:
        with db(primary,0) as c:
            c.execute("BEGIN IMMEDIATE")
            if token!="intent":  # Only the one registered logical operation is in scope.
                return "blocked"
            prior = c.execute("SELECT rev,action,destination,digest FROM effects WHERE token=?",
                              (token,)).fetchone()
            if prior is not None:
                return "confirmed" if prior==EXPECTED else "conflict"
            grant = c.execute("SELECT * FROM grant_state").fetchone()
            if (not grant or grant[:4]!=EXPECTED or grant[4]!=1 or now>=grant[5]
                    or grant[6]!=0 or now>55):
                return "blocked"
            c.execute("INSERT INTO effects VALUES(?,?,?,?,?,?)",(token,*EXPECTED,now))
        return "accepted"
    except sqlite3.OperationalError as e:
        if "locked" not in str(e):
            raise
        return "unknown"


def warn(local, now, token="opaque-1"):
    # Only a fixed prompt and local opaque token. No arbitrary message input.
    try:
        with db(local,0) as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM permit WHERE token=? AND allowed=1 AND expires>?",
                             (token,now)).fetchone():
                return "blocked"
            cursor = c.execute("INSERT OR IGNORE INTO prompts VALUES(?,?)",(token,GENERIC))
            return "sent" if cursor.rowcount else "duplicate"
    except sqlite3.OperationalError as e:
        if "locked" not in str(e):
            raise
        return "unknown"


def inject(change, channel, prior):
    with TemporaryDirectory(prefix="simon07_") as root:
        primary,local = initialize(root,change,channel,prior)
        with exclusive(primary), (exclusive(local) if channel=="locked" else nullcontext()):
            during = commit(primary,40)
            prompt = warn(local,40)
            repeat = warn(local,40)
        after = commit(primary,50)
        retry = commit(primary,55)
        with db(local) as c:
            bodies = c.execute("SELECT body FROM prompts").fetchall()
        with db(primary) as c:
            effects = c.execute("SELECT at FROM effects").fetchall()
        assert during=="unknown"
        assert prompt=={"available":"sent","locked":"unknown"}.get(channel,"blocked")
        assert repeat==("duplicate" if channel=="available" else prompt)
        assert bodies==([(GENERIC,)] if channel=="available" else [])
        assert effects==([(35,)] if prior else [(50,)] if change=="valid" else [])
        assert after==("confirmed" if prior else "accepted" if change=="valid" else "blocked")
        assert retry==("confirmed" if effects else "blocked")
        return dict(change=change,channel=channel,prior=int(prior),during=during,warning=prompt,
                    after=after,retry=retry,accepted_new=len(effects)-int(prior),
                    duplicate=max(0,len(effects)-1),prompts=len(bodies))


def veto_audit():
    rows = []
    for profile in ("none","20","35","40","50","false_stop"):
        outcomes=[]
        for c in cases():
            at = None
            if profile=="false_stop":
                # Deliberately invalid stress assumption: every job is incorrectly stopped.
                at=35
            elif profile!="none" and c.truth in CLOSED:
                at=int(profile)
            outcomes.append(run(c,RULES["staged20"],veto_at=at))
        def total(k):
            return sum(r[k] for r in outcomes)
        rows.append(dict(profile=profile,completed=total("completed"),
                         alerts=sum(r["delivered"] is not None for r in outcomes),
                         stale=total("stale_notice"),unused=total("prepared_unused"),
                         blocked_attempts=total("blocked_attempts")))
    return rows


if __name__=="__main__":
    records = [inject(*args) for args in product(CHANGES,CHANNELS,(False,True))]
    save("autonomy_faults.csv",records)
    veto = veto_audit()
    save("autonomy_veto.csv",veto)
    for row in veto:
        print(row)
    from collections import Counter
    for col in ("during","warning","after","retry"):
        print(col,Counter(r[col] for r in records))
