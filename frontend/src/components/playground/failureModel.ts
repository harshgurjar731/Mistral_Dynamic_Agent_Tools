/**
 * A failed run in plain words: what kind of problem it was and what to do.
 *
 * The kinds follow the backend's own classification (workflow_engine/failures.py):
 * a service that did not answer is worth trying again, a guardrail is the
 * agent's setting, and the rest is in the inputs or the workflow. The raw
 * error is always shown next to this; this only says how to read it.
 */
export interface FailureReading {
  title: string;
  meaning: string;
  next: string[];
}

const RULES: { test: RegExp; reading: FailureReading }[] = [
  {
    test: /blocked by guardrail/i,
    reading: {
      title: "A safety guardrail refused the text",
      meaning:
        "The agent at this step has a guardrail, and it blocked what the step was given or wrote.",
      next: [
        "Check the inputs for content the guardrail would refuse.",
        "If the content is fine, adjust the guardrail on the agent's page.",
      ],
    },
  },
  {
    test: /\b(401|403)\b|unauthori[sz]ed|forbidden|invalid api key|authentication failed|access denied|permission denied|credential/i,
    reading: {
      title: "A service refused the sign-in",
      meaning:
        "The step reached another service, but the key or account it used was missing, wrong or not allowed to do this.",
      next: [
        "Check the key or connection this step uses in the vault or under connectors.",
        "Then resume the run from the failed step.",
      ],
    },
  },
  {
    test: /\b429\b|rate.?limit|too many requests|overloaded|capacity/i,
    reading: {
      title: "The service was too busy",
      meaning: "Too many requests were made in a short time, so the service turned this one away.",
      next: ["Wait a minute, then resume the run from the failed step."],
    },
  },
  {
    test: /could not connect|connection (error|reset|refused|aborted|closed)|connecterror|getaddrinfo|name or service not known|server disconnected|service unavailable|bad gateway|\b50[234]\b/i,
    reading: {
      title: "A service could not be reached",
      meaning: "The step could not connect to a service it needs, or the service was down.",
      next: [
        "Check that the service is running and reachable.",
        "Then resume the run from the failed step.",
      ],
    },
  },
  {
    test: /timed? ?out|read operation|did not answer/i,
    reading: {
      title: "The step took too long",
      meaning: "The step did not finish in the time it is allowed.",
      next: [
        "Resume the run: a slow answer is often temporary.",
        "If it happens again, try a smaller input or a faster model for this step.",
      ],
    },
  },
  {
    test: /no such (table|column)|syntax error at|operationalerror|programmingerror|integrityerror|constraint failed|violates .* constraint|sqlalchemy|\bsql\b/i,
    reading: {
      title: "The database refused the request",
      meaning:
        "The step's database statement failed, for example because a table, column or record is not what the workflow expects.",
      next: [
        "Check that the values you gave exist in the database.",
        "If they do, use Fix with AI to correct the step.",
      ],
    },
  },
  {
    test: /output schema|does not match (the|its) schema|not a json object|jsondecodeerror|invalid json/i,
    reading: {
      title: "A step's answer had the wrong shape",
      meaning: "The step answered, but not in the form the next step needs.",
      next: [
        "Run it again: a model's answer can differ between runs.",
        "If it happens again, use Fix with AI to correct the step.",
      ],
    },
  },
  {
    test: /missing|keyerror|required|undefined variable|is not defined|validationerror|must be|field required/i,
    reading: {
      title: "The step did not get the data it needs",
      meaning: "A value the step reads was missing or not in the expected form.",
      next: [
        "Check the inputs below and run again with corrected values.",
        "If the inputs are right, an earlier step did not produce the value: use Fix with AI.",
      ],
    },
  },
  {
    test: /division by zero|typeerror|indexerror|attributeerror|valueerror|unsupported operand|index out of range|could not convert|has no attribute/i,
    reading: {
      title: "The step's own code failed",
      meaning: "The step's code could not work with the values it was given.",
      next: [
        "Check the inputs for a value that is unusual, such as zero, empty or in another format, and run again.",
        "If the inputs are right, use Fix with AI to correct the step.",
      ],
    },
  },
  {
    test: /\b404\b|not found|does not exist|no longer exists/i,
    reading: {
      title: "Something the step uses was not found",
      meaning:
        "The step asked for a record, file, agent or tool that does not exist, or no longer does.",
      next: [
        "Check names and ids in the inputs.",
        "If they are right, open the workflow and check what this step uses.",
      ],
    },
  },
];

const OTHER: FailureReading = {
  title: "The step ran into an error",
  meaning: "The error text above is what the step reported.",
  next: [
    "Check the inputs and run again.",
    "If the inputs are right, use Fix with AI to correct the step.",
  ],
};

export function readFailure(
  error: string | null,
  status: string,
  stepType: string | null,
): FailureReading {
  if (/CANCEL|TERMINATED/.test(status))
    return {
      title: "The run was stopped",
      meaning: "Someone stopped it before it finished. Steps that were already done are kept.",
      next: ["Run it again when you are ready."],
    };
  const text = error ?? "";
  if (stepType === "human_review" && /reject/i.test(text))
    return {
      title: "The reviewer rejected it",
      meaning: "A person reviewed the run at this step and did not approve it.",
      next: ["Read the reviewer's comment, correct the inputs and run again."],
    };
  const found = RULES.find((r) => r.test.test(text));
  if (found) return found.reading;
  return status === "TIMED_OUT" ? RULES.find((r) => r.test.test("timed out"))!.reading : OTHER;
}
