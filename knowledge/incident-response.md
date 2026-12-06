# Incident response process

## Severity levels
- SEV1: customer-facing outage or data loss. Page on-call, IC assigned, status page within 15 min.
- SEV2: major degradation or a single critical feature down. On-call engaged, updates every 30 min.
- SEV3: minor impact with a workaround available. Handle in business hours.

## First 15 minutes
1. Declare the incident and open a channel `#inc-<date>-<short-name>`. Assign an Incident Commander (IC) and a scribe.
2. Assess impact: error rate, latency (p95/p99), affected regions and customers. Check the SLO burn-rate alerts.
3. Mitigate before root-causing. Roll back the latest deploy, fail over, scale out, or toggle a feature flag off.
4. Communicate: internal update, then status page for SEV1/SEV2.

## Investigation heuristics
- "What changed?": deploys, config, feature flags, infra changes, certificate expiry, upstream providers.
- Compare the four golden signals (latency, traffic, errors, saturation) before and after the start time.
- Check dependencies: DB connections and slow queries, cache hit rate, third-party status pages, DNS.

## After the incident
- Blameless postmortem within 5 business days: timeline, impact, root cause, contributing factors, what went well, action items with owners and dates.
- Every SEV1 action item that prevents recurrence is prioritized above feature work.
