<!--
The human author writes the agent-facing problem statement.
Frame it for the Helix task type:
  Bug fix -> observed faulty behaviour, expected behaviour and reproduction
  Feature -> the new behaviour or capability and its public contract
  Change  -> the structural goal with behaviour preserved, or the performance
             goal with correctness preserved
Metadata mapping in task.toml:
  Bug fix -> bug_fix; Feature -> feature; Change -> refactor or performance.
For features and refactors, state the public symbols, signatures and behaviour
required by the tests without prescribing their implementation. For bug fixes
and performance tasks, describe symptoms without disclosing the cause or fix.
The agent receives environment/media/ files at /media in its container. Refer
to every attachment by its /media/... path without explaining away the visual
information needed to solve the task. Do not reference hidden tests, solutions,
PRs or commits. Delete this whole comment before uploading the finished task;
the evaluated agent sees this file verbatim.
-->
