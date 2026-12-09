---- MODULE RpcLifecycleBuggy ----
\* 模型自检用的变异体：listener 异常杀死读循环。
\* 这不是生产实现；生产实现对应 RpcLifecycle.tla。
EXTENDS Naturals, FiniteSets

CONSTANTS Requests, MaxOps

VARIABLES phase, sent, pending, responded, failed, stdoutOpen, readLoopAlive, operations

vars == <<phase, sent, pending, responded, failed, stdoutOpen, readLoopAlive, operations>>

TypeOK ==
    /\ phase \in {"idle", "running", "stopped"}
    /\ sent \subseteq Requests
    /\ pending \subseteq Requests
    /\ responded \subseteq Requests
    /\ failed \subseteq Requests
    /\ stdoutOpen \in BOOLEAN
    /\ readLoopAlive \in BOOLEAN
    /\ operations \in 0..MaxOps

Init ==
    /\ phase = "idle"
    /\ sent = {}
    /\ pending = {}
    /\ responded = {}
    /\ failed = {}
    /\ stdoutOpen = FALSE
    /\ readLoopAlive = TRUE
    /\ operations = 0

Start ==
    /\ operations < MaxOps
    /\ phase = "idle"
    /\ phase' = "running"
    /\ stdoutOpen' = TRUE
    /\ readLoopAlive' = TRUE
    /\ sent' = sent
    /\ pending' = pending
    /\ responded' = responded
    /\ failed' = failed
    /\ operations' = operations + 1

Send(r) ==
    /\ operations < MaxOps
    /\ phase = "running"
    /\ r \notin sent
    /\ sent' = sent \cup {r}
    /\ pending' = pending \cup {r}
    /\ phase' = phase
    /\ stdoutOpen' = stdoutOpen
    /\ readLoopAlive' = readLoopAlive
    /\ responded' = responded
    /\ failed' = failed
    /\ operations' = operations + 1

Response(r) ==
    /\ operations < MaxOps
    /\ phase = "running"
    /\ stdoutOpen
    /\ readLoopAlive
    /\ r \in pending
    /\ pending' = pending \ {r}
    /\ responded' = responded \cup {r}
    /\ phase' = phase
    /\ sent' = sent
    /\ failed' = failed
    /\ stdoutOpen' = stdoutOpen
    /\ readLoopAlive' = readLoopAlive
    /\ operations' = operations + 1

ListenerBoom ==
    \* 变异：listener 异常让读循环退出；pending 永远等不到响应。
    /\ operations < MaxOps
    /\ phase = "running"
    /\ stdoutOpen
    /\ readLoopAlive
    /\ readLoopAlive' = FALSE
    /\ phase' = phase
    /\ sent' = sent
    /\ pending' = pending
    /\ responded' = responded
    /\ failed' = failed
    /\ stdoutOpen' = stdoutOpen
    /\ operations' = operations + 1

Stop ==
    /\ operations < MaxOps
    /\ phase = "running"
    /\ phase' = "stopped"
    /\ stdoutOpen' = FALSE
    /\ readLoopAlive' = readLoopAlive
    /\ failed' = failed \cup pending
    /\ pending' = {}
    /\ sent' = sent
    /\ responded' = responded
    /\ operations' = operations + 1

Next ==
    \/ Start
    \/ \E r \in Requests : Send(r)
    \/ \E r \in Requests : Response(r)
    \/ ListenerBoom
    \/ Stop
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

ReadLoopAlive == readLoopAlive

===="
