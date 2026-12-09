---- MODULE FileQueue ----
EXTENDS Naturals, FiniteSets

CONSTANTS Clients, MaxOps

NULL == 0
Statuses == {"idle", "waiting", "critical", "done"}

VARIABLES status, owner, operations

vars == <<status, owner, operations>>

TypeOK ==
    /\ status \in [Clients -> Statuses]
    /\ owner \in Clients \cup {NULL}
    /\ operations \in 0..MaxOps

Init ==
    /\ status = [c \in Clients |-> "idle"]
    /\ owner = NULL
    /\ operations = 0

Request(c) ==
    /\ operations < MaxOps
    /\ status[c] = "idle"
    /\ status' = [status EXCEPT ![c] = "waiting"]
    /\ owner' = owner
    /\ operations' = operations + 1

Acquire(c) ==
    /\ operations < MaxOps
    /\ status[c] = "waiting"
    /\ owner = NULL
    /\ status' = [status EXCEPT ![c] = "critical"]
    /\ owner' = c
    /\ operations' = operations + 1

Release(c) ==
    /\ operations < MaxOps
    /\ status[c] = "critical"
    /\ owner = c
    /\ status' = [status EXCEPT ![c] = "done"]
    /\ owner' = NULL
    /\ operations' = operations + 1

Cancel(c) ==
    /\ operations < MaxOps
    /\ status[c] = "waiting"
    /\ status' = [status EXCEPT ![c] = "done"]
    /\ owner' = owner
    /\ operations' = operations + 1

Next ==
    \/ \E c \in Clients : Request(c)
    \/ \E c \in Clients : Acquire(c)
    \/ \E c \in Clients : Release(c)
    \/ \E c \in Clients : Cancel(c)
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

MutualExclusion ==
    owner = NULL \/ {c \in Clients : status[c] = "critical"} = {owner}

OwnerIsCritical ==
    owner = NULL \/ status[owner] = "critical"

WaitingIsNotOwner ==
    \A c \in Clients : status[c] = "waiting" => owner # c

CriticalCount ==
    Cardinality({c \in Clients : status[c] = "critical"}) <= 1

DoneIsNotOwner ==
    \A c \in Clients : status[c] = "done" => owner # c

===="
