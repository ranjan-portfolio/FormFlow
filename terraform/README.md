# FormFlow proof of concept on AWS

Terraform for [the POC diagram](../docs/poc-architecture.svg). Each folder in `modules/` is a complete Terraform project with its own inputs (`variables.tf`), outputs (`outputs.tf`) and state file. `deploy.sh` runs them parents first and gives each module its parents' outputs.

## Order

Children are deleted in the reverse order.

| # | Module | Creates | Parents |
|---|---|---|---|
| 1 | `state-bucket` | S3 bucket for the state files | |
| 2 | `vpc` | VPC | |
| 3 | `subnets` | 2 public and 2 private subnets | `vpc` |
| 4 | `route-tables` | Public and private route tables | `vpc`, `subnets` |
| 5 | `internet-gateway` | Internet gateway and the public route | `vpc`, `route-tables` |
| 6 | `eip` | Fixed outbound address | `internet-gateway` |
| 7 | `nat-gateway` | NAT gateway and the private route | `subnets`, `route-tables`, `internet-gateway`, `eip` |
| 8 | `vpc-endpoints` | Private, free routes to DynamoDB and S3 | `vpc`, `route-tables` |
| 9 | `security-groups` | Firewall rules for each service | `vpc` |
| 10 | `dynamodb` | Decision and mock workitem tables | |
| 11 | `ecr` | Image repository | |
| 12 | `secrets` | An empty secret for the worker | |
| 13 | `logs` | Log groups | |
| 14 | `iam` | Two roles for each service | `dynamodb`, `ecr`, `secrets`, `logs` |
| 15 | `ecs-cluster` | Cluster and service names | |
| 16 | `mock-api` | Mock policy and workitem APIs | network, `ecr`, `logs`, `iam`, `ecs-cluster` |
| 17 | `worker` | The LangGraph worker | the same, and `dynamodb`, `secrets`, `mock-api` |
| 18 | `dns-zone` | DNS zone for the console | |
| 19 | `certificate` | HTTPS certificate | `dns-zone` |
| 20 | `load-balancer` | Load balancer with staff sign-in | network, `dns-zone`, `certificate` |
| 21 | `console` | Operations console | network, `dynamodb`, `ecr`, `logs`, `iam`, `ecs-cluster`, `load-balancer` |

`ORDER` at the top of `deploy.sh` is the exact list.

## Before you start

- Terraform 1.10 or later, the AWS CLI (signed in), `jq`, Docker and `uv`.
- An AWS account. This costs money from the first hour: roughly **$90 to $100 a month** if left running, mostly the NAT gateway, load balancer and three containers. Check it with the [AWS calculator](https://calculator.aws). Delete everything when you are not using it.

## Deploy the worker

This part needs no domain and no Entra ID.

1. In `environments/poc/worker.tfvars`, replace each `CHANGE_ME` with the value from `.env`.
2. Stop the worker on your computer. Two workers on one mailbox would each handle and forward every email.

        docker compose stop worker

3. Create the empty secret and fill it from `.env`:

        ./deploy.sh up --to secrets
        ./deploy.sh secrets

4. Create the rest. This also builds and pushes the image:

        ./deploy.sh up --to worker

5. Follow the worker's log:

        aws logs tail /formflow-poc/worker --follow --region eu-west-2

## Add the console

1. `dns-zone.tfvars`: a name under a domain you own, such as `formflow.example.com`.
2. `security-groups.tfvars`: the addresses that may open the console.
3. In Entra ID, register a web app with the redirect URI `https://YOUR-NAME/oauth2/idpresponse`, and create a client secret. Under Enterprise applications, turn on **Assignment required** and assign your staff. Otherwise anyone in the tenant can sign in.
4. `load-balancer.tfvars`: the tenant ID and client ID.
5. Run `./deploy.sh up`. It stops once and prints four NS records. Add them where the parent domain is managed, then run it again. It asks for the client secret.
6. `./deploy.sh output --only load-balancer` shows the address.

## Everyday commands

| Command | Does |
|---|---|
| `./deploy.sh status` | Lists what exists |
| `./deploy.sh plan --only vpc` | Shows changes without making them |
| `./deploy.sh up --only vpc` | Creates or updates one module |
| `./deploy.sh image`, then `./deploy.sh up` | Releases new FormFlow code |
| `./deploy.sh secrets` | Copies changed credentials and restarts the worker |
| `./deploy.sh down --only console` | Deletes one module, if nothing uses it |
| `./deploy.sh down` | Deletes everything except the state bucket, **including all decisions** |

Terraform asks before each change. `--yes` skips the questions.

## Use one module on its own

    cd modules/vpc
    terraform init -backend-config="bucket=MY-BUCKET" -backend-config="key=my/vpc.tfstate" -backend-config="region=eu-west-2"
    terraform apply -var name=demo -var region=eu-west-2 -var vpc_cidr=10.0.0.0/16

A module with parents works the same way: pass their IDs as variables. They do not have to come from these modules.

## Good to know

- **Secrets:** worker credentials never enter a state file. The console's Entra client secret does, because AWS stores it in the load balancer rule. The state bucket is private and encrypted; limit who can read it.
- **`environments/poc/state-bucket.tfstate`** is the only state file on your computer, because the bucket cannot hold its own. Keep it.
- **Made-up data only.** The worker uses Groq and Gemini. The Bedrock permission is ready, but FormFlow has no Bedrock code yet.
- **One of each thing.** One NAT gateway and one container per service: if a zone fails, FormFlow stops until it is back or ECS has moved the container. Nothing is lost, because emails stay in the mailbox.
- **Another environment:** copy `environments/poc` to `environments/test`, change `NAME` and the addresses, then use `ENVIRONMENT=test ./deploy.sh up`. Two environments cannot share an AWS account and region yet, because the app fixes the mock table's name.
