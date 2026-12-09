---- MODULE SessionTree ----
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS MaxEntries, MaxOps

NULL == 0
EntryId == 1..MaxEntries
Kinds == {"message", "assistant", "compaction", "thinking"}

VARIABLES present, parent, kind, firstKept, leaf, nextId, operations

vars == <<present, parent, kind, firstKept, leaf, nextId, operations>>

TypeOK ==
    /\ present \subseteq EntryId
    /\ parent \in [EntryId -> EntryId \cup {NULL}]
    /\ kind \in [EntryId -> Kinds]
    /\ firstKept \in [EntryId -> EntryId \cup {NULL}]
    /\ leaf \in EntryId \cup {NULL}
    /\ nextId \in 1..(MaxEntries + 1)
    /\ operations \in 0..MaxOps

Init ==
    /\ present = {}
    /\ parent = [id \in EntryId |-> NULL]
    /\ kind = [id \in EntryId |-> "message"]
    /\ firstKept = [id \in EntryId |-> NULL]
    /\ leaf = NULL
    /\ nextId = 1
    /\ operations = 0

CanAppend(id) ==
    /\ id = nextId
    /\ id <= MaxEntries
    /\ operations < MaxOps

AppendMessage(id) ==
    /\ CanAppend(id)
    /\ parent' = [parent EXCEPT ![id] = leaf]
    /\ kind' = [kind EXCEPT ![id] = "message"]
    /\ firstKept' = firstKept
    /\ present' = present \cup {id}
    /\ leaf' = id
    /\ nextId' = id + 1
    /\ operations' = operations + 1

AppendAssistant(id) ==
    /\ CanAppend(id)
    /\ parent' = [parent EXCEPT ![id] = leaf]
    /\ kind' = [kind EXCEPT ![id] = "assistant"]
    /\ firstKept' = firstKept
    /\ present' = present \cup {id}
    /\ leaf' = id
    /\ nextId' = id + 1
    /\ operations' = operations + 1

AppendCompaction(id, kept) ==
    /\ CanAppend(id)
    /\ kept \in present \cup {NULL}
    /\ parent' = [parent EXCEPT ![id] = leaf]
    /\ kind' = [kind EXCEPT ![id] = "compaction"]
    /\ firstKept' = [firstKept EXCEPT ![id] = kept]
    /\ present' = present \cup {id}
    /\ leaf' = id
    /\ nextId' = id + 1
    /\ operations' = operations + 1

Branch(id) ==
    /\ operations < MaxOps
    /\ id \in present
    /\ leaf' = id
    /\ present' = present
    /\ parent' = parent
    /\ kind' = kind
    /\ firstKept' = firstKept
    /\ nextId' = nextId
    /\ operations' = operations + 1

ResetLeaf ==
    /\ operations < MaxOps
    /\ leaf' = NULL
    /\ present' = present
    /\ parent' = parent
    /\ kind' = kind
    /\ firstKept' = firstKept
    /\ nextId' = nextId
    /\ operations' = operations + 1

Next ==
    \/ \E id \in EntryId : AppendMessage(id)
    \/ \E id \in EntryId : AppendAssistant(id)
    \/ \E id \in EntryId : \E kept \in present \cup {NULL} : AppendCompaction(id, kept)
    \/ \E id \in present : Branch(id)
    \/ ResetLeaf
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

RECURSIVE PathOf(_)
PathOf(id) ==
    IF id = NULL THEN <<>>
    ELSE Append(PathOf(parent[id]), id)

CompactionIndexes(path) ==
    {i \in 1..Len(path) : kind[path[i]] = "compaction"}

LastCompactionIndex(path) ==
    IF CompactionIndexes(path) = {}
    THEN 0
    ELSE CHOOSE i \in CompactionIndexes(path) :
        \A j \in CompactionIndexes(path) : i >= j

FirstKeptIndex(path, c) ==
    LET kept == firstKept[path[c]]
    IN IF \E i \in 1..(c - 1) : path[i] = kept
       THEN CHOOSE i \in 1..(c - 1) : path[i] = kept
       ELSE 0

ContextIds(path) ==
    LET c == LastCompactionIndex(path)
    IN IF c = 0
       THEN {path[i] : i \in 1..Len(path)}
       ELSE LET f == FirstKeptIndex(path, c)
            IN {path[c]}
               \cup (IF f = 0 THEN {}
                     ELSE {path[i] : i \in f..(c - 1)})
               \cup {path[i] : i \in (c + 1)..Len(path)}

LeafPresent == leaf = NULL \/ leaf \in present

ParentsPresent ==
    \A id \in present : parent[id] = NULL \/ parent[id] \in present

NoSelfParent ==
    \A id \in present : parent[id] # id

LeafPathAcyclic ==
    \A id \in present :
        \A i, j \in 1..Len(PathOf(id)) :
            i # j => PathOf(id)[i] # PathOf(id)[j]

ContextSubsetPath ==
    leaf = NULL \/ ContextIds(PathOf(leaf)) \subseteq present

ContextSummaryFirst ==
    leaf = NULL \/ LET path == PathOf(leaf)
        c == LastCompactionIndex(path)
        IN c = 0 \/ path[c] \in ContextIds(path)

CompactionBoundary ==
    leaf = NULL \/ LET path == PathOf(leaf)
        c == LastCompactionIndex(path)
        context == ContextIds(path)
        IN c = 0 \/ LET f == FirstKeptIndex(path, c)
            IN /\ (f = 0 \/ (f <= c /\ path[f] \in context))
               /\ (f = 0 => context \cap {path[i] : i \in 1..(c - 1)} = {})
               /\ (f > 0 => context \cap {path[i] : i \in 1..(f - 1)} = {})
               /\ \A i \in (c + 1)..Len(path) : path[i] \in context

===="
