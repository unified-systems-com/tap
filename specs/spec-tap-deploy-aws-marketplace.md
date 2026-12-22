# TAP On One AWS Instance: Marketplace Launch

Part of the single-instance AWS deployment. The deployment's philosophy, goals, build order, sources,
conflicts, future and open decisions live in [`spec-tap-deploy-aws.md`](spec-tap-deploy-aws.md); this spec holds the AWS
Marketplace launch route. Its requirement moved here unchanged from that spec on 2026-12-22
(Issue# 2109 - tap); its identifier is unchanged.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-aws-marketplace | [Marketplace Listing](#marketplace-listing) | Retired | Retired 2026-12-03: no AMI in this plan; a listing, if it returns, wraps the same bootstrap |

### Marketplace Listing
----
RID: `req-tap-aws-marketplace`

Status: `Retired`

Retired 2026-12-03: this deployment builds no AMI, so there is nothing to list. If a Marketplace
listing returns, it wraps the same stock-image bootstrap and playbook ([Future](spec-tap-deploy-aws.md#future)), and its
policies (no credentials in the AMI, the "Test this version" scan, usage instructions, GovCloud seller
enablement) are re-checked then. The sources consulted for the earlier draft stay in [Development](spec-tap-deploy-aws.md#development).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-marketplace-1 | Pre-Scan Passes | Retired | Retired 2026-12-03 with the requirement. | |
| req-tap-aws-marketplace-2 | Instructions Complete | Retired | Retired 2026-12-03 with the requirement; the usage instructions this spec asks for are owed regardless. | |
| req-tap-aws-marketplace-3 | Same Build, Both Partitions | Retired | Retired 2026-12-03 with the requirement; `req-tap-aws-provision-1` covers both partitions. | |
