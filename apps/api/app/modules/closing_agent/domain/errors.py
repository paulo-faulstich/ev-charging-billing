class AgentNotConfigured(RuntimeError):
    """No model key in this deployment; the agent is off and the closing works without it."""


class PeriodNotOpen(RuntimeError):
    pass


class RunNotFound(LookupError):
    pass


class ProposalNotFound(LookupError):
    pass


class ProposalNotPending(RuntimeError):
    """Already approved, rejected or stale, or a question rather than a proposal."""


class ProposalStale(RuntimeError):
    """The month changed by another hand since the agent looked at it."""


class DecisionNoteRequired(ValueError):
    """Accepting a finding is the manager's decision, with the manager's reason."""
