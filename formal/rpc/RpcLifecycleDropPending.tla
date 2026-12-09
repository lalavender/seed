---- MODULE RpcLifecycleDropPending ----
\* 模型自检用的变异体：stdout 关闭时只清空 pending，不把请求标记为 failed。
\* 这不是生产实现；生产实现对应 RpcLifecycle.tla。
EXTENDS Naturals, FiniteSets

CONSTANTS Requests, MaxOps

Phases == {"idle", "running", "stopped"}

VARIABLES phase, sent, pending, responded, failed, stdoutOpen, operations

vars == <<phase, sent, pending, responded, failed, stdoutOpen, operations>>

TypeOK ==
    /\ phase \in Phases
    /\ sent \subseteq Requests
    /\ pending \subseteq Requests
    /\ responded \subseteq Requests
    /\ failed \subseteq Requests
    /\ stdoutOpen \in BOOLEAN
    /\ operations \in 0..MaxOps

Init ==
    /\ phase = "idle"
    /\ sent = {}
    /\ pending = {}
    /\ responded = {}
    /\ failed = {}
    /\ stdoutOpen = FALSE
    /\ operations = 0

Start ==
    /\ operations < MaxOps
    /\ phase = "idle"
    /\ phase' = "running"
    /\ stdoutOpen' = TRUE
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
    /\ responded' = responded
    /\ failed' = failed
    /\ operations' = operations + 1

Response(r) ==
    /\ operations < MaxOps
    /\ phase = "running"
    /\ stdoutOpen
    /\ r \in pending
    /\ pending' = pending \ {r}
    /\ responded' = responded \cup {r}
    /\ phase' = phase
    /\ sent' = sent
    /\ failed' = failed
    /\ stdoutOpen' = stdoutOpen
    /\ operations' = operations + 1

ListenerBoom ==
    \* 真实代码捕获 listener 异常，读循环和 pending 都不变。
    /\ operations < MaxOps
    /\ phase = "running"
    /\ stdoutOpen
    /\ UNCHANGED <<phase, sent, pending, responded, failed, stdoutOpen>>
    /\ operations' = operations + 1

\* 变异：丢掉 pending，不加入 failed。
StdoutClose ==
    /\ operations < MaxOps
    /\ phase = "running"
    /\ stdoutOpen
    /\ stdoutOpen' = FALSE
    /\ failed' = failed
    /\ pending' = {}
    /\ phase' = phase
    /\ sent' = sent
    /\ responded' = responded
    /\ operations' = operations + 1

Stop ==
    /\ operations < MaxOps
    /\ phase = "running"
    /\ phase' = "stopped"
    /\ stdoutOpen' = FALSE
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
    \/ StdoutClose
    \/ Stop
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

Partition ==
    /\ sent = pending \cup responded \cup failed
    /\ pending \cap responded = {}
    /\ pending \cap failed = {}
    /\ responded \cap failed = {}

PendingOnlyRunning ==
    phase = "running" \/ pending = {}

StoppedNoStdout ==
    phase = "stopped" => ~stdoutOpen

ListenerKeepsPending ==
    \* ListenerBoom 不改变 pending；该不变式由动作本身保证，这里留作可读断言。
    phase = "running" => pending \subseteq sent

===="
