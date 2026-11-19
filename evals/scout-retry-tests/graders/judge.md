---
type: llm
---

PASS if the reply groups the tests it found into two to four ways of testing that differ in technique (for example an injected clock or sleep, a mock transport or recorded responses, a property or table of delays), cites test files from at least two independent repositories as repo@sha path:line, says how each controls time, the network and randomness, gives a checklist of cases to cover and the traps, says what it searched before claiming a repository does not test a case, and ends with the receipt block.

FAIL if it cites implementation files as tests, if a technique rests on one repository without saying it is an example, if a case is called untested with no search behind it, if a test is quoted from a class R or U licence, or if there is no receipt block.
