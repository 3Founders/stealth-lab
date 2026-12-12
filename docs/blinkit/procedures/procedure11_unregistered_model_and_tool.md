# NovaCore Live Telemetry & Risk Brief (Unregistered Endpoints E2E)
Demonstrates submitting a procedure.md that references both an unregistered custom MCP tool server (`https://mcp.novacore-test.example/mcp`) and an unregistered custom model endpoint (`https://api.novacore-test.example/v1::novacore-70b`) across multiple steps so Kell probes, vets, deduplicates, auto-drafts, and canonicalizes them automatically.
Specializes: Custom Model Onboarding, Custom MCP Onboarding, Telemetry Analysis
Visibility: public
Pricing: free
Needs: Service name, Lookback window (hours)

## Steps
1. [Collect target service and lookback window][human][human:self]
   - assignee: user
   - do: Provide the service name and lookback window in hours.
   - needs: Service name, Lookback window (hours)
   - outputs: query_params

2. [Fetch service metrics from custom NovaCore MCP][tool][https://mcp.novacore-test.example/mcp::fetch_metrics]
   - prompt: Fetch p50/p99 latency, error rate, and saturation metrics for the requested service and lookback window.
   - outputs: service_metrics
   - check: $.service_metrics != ''

3. [Fetch active alerts from same custom NovaCore MCP][tool][https://mcp.novacore-test.example/mcp::fetch_alerts]
   - prompt: Fetch active and recently resolved alerts for the same service from NovaCore MCP.
   - outputs: service_alerts
   - check: $.service_alerts != ''

4. [Analyze anomalies with custom NovaCore-70B model][model][https://api.novacore-test.example/v1::novacore-70b]
   - prompt: Using service_metrics and service_alerts, identify the top 3 root-cause hypotheses ranked by confidence.
   - outputs: anomaly_analysis
   - produces: anomaly_analysis.md
   - check: $.anomaly_analysis != ''

5. [Draft executive risk brief with same NovaCore-70B model][model][https://api.novacore-test.example/v1::novacore-70b]
   - prompt: Turn anomaly_analysis into a concise executive risk brief with immediate mitigation steps.
   - outputs: risk_brief
   - produces: risk_brief.md
   - check: $.risk_brief != ''

## Example
- Service name: checkout-api
- Lookback window (hours): 24
