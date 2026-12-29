# Running Integration Hub locally

Integration Hub services can be run locally using [Azure Service Bus emulator](https://learn.microsoft.com/en-us/azure/service-bus-messaging/overview-emulator) and [Docker Compose](https://docs.docker.com/compose/).

## Table of Contents

- [Quick Start Commands](#quick-start-commands)
- [Prerequisites](#prerequisites)
- [Configuration](#configuration)
  - [Service Bus Emulator Configuration](#service-bus-emulator-configuration)
  - [Local SQL Server](#local-sql-server)
  - [Connecting to SQL Server from Your Machine](#connecting-to-sql-server-from-your-machine)
  - [macOS-Specific Setup](#macos-specific-setup)
  - [SSL Certificates (Corporate Networks)](#ssl-certificates-corporate-networks)
- [Startup](#startup)
  - [Build and start containers](#build-and-start-containers)
  - [Review logs](#review-logs)
  - [Rebuilding Containers](#rebuilding-containers)
  - [Interact with Azure Service Bus emulator](#interact-with-azure-service-bus-emulator)
  - [Using Python MLLP Send to test](#using-python-mllp-send-to-test)
  - [Using the HAPI test panel](#using-the-hapi-test-panel-to-connect-to-the-service-bus-emulator-macos)
  - [Running the Message Replay Job](#running-the-message-replay-job)
  - [Stopping the stack](#stopping-the-stack)
- [Using Just](#using-just)
- [DevContainer Usage](#devcontainer-usage)

> [!IMPORTANT]
> To run `just` commands in the `local/` directory, you must first set up a Python virtual environment using `uv venv` with no dependencies. Run this once in the `local/` folder:
>
> ```bash
> # in local/
> uv venv
> ```
>
> This creates a `.venv` directory that `just` uses. Remember to `source .venv/bin/activate` before using just

## Quick Start Commands

Common tasks for local development:

| Task                                  | Command                                                        |
| ------------------------------------- | -------------------------------------------------------------- |
| Generate secrets                      | `just secrets`                                                 |
| Start PHW integration flow            | `just start phw-to-mpi`                                        |
| Start all profiles                    | `docker compose --profile "*" up -d`                           |
| View live logs (all services)         | `just logs`                                                    |
| View logs for specific service        | `just logs mpi-hl7-topic-mock-receiver`                            |
| Send test HL7 message                 | `just send ./sample_messages/phw-to-mpi.sample.hl7`            |
| Send test HL7 message to a given port | `just send ./sample_messages/chemocare-to-mpi.sample.hl7 2578` |
| Run the message replay job            | `just run replay`                                              |
| Stop all containers                   | `just stop`                                                    |

For more commands, run `just --list`.

## Prerequisites

- [Docker Desktop](https://docs.docker.com/desktop/)
- Minimum hardware Requirements:
  - 2 GB RAM
  - 5 GB of Disk space
- WSL Enablement (Only for Windows):
  - [Install Windows Subsystem for Linux (WSL) | Microsoft Learn](https://learn.microsoft.com/en-us/windows/wsl/install)
  - [Configure Docker to use WSL](https://docs.docker.com/desktop/features/wsl/)

## Configuration

- Create required `.secrets` file from the `.secrets-template` in `local` folder:

```
python3 generate_secrets.py > .secrets
```

### Service Bus Emulator Configuration

The [ServiceBusEmulatorConfig.json](./ServiceBusEmulatorConfig.json) file defines the queues and topics used by the local Service Bus emulator. This configuration creates the message routing infrastructure that connects all the services.

**What's inside:**

- **Queues**: Named channels where messages wait to be processed (e.g., `local-inthub-phw-transformer-ingress`)
- **Queue Properties**: Settings like message retention time (`DefaultMessageTimeToLive`), lock duration, and session support

**Adding a new queue:**

1. Open `ServiceBusEmulatorConfig.json`
2. Add a new queue entry under `Namespaces[0].Queues[]`:

```json
{
  "Name": "local-inthub-my-new-queue",
  "Properties": {
    "DeadLetteringOnMessageExpiration": false,
    "DefaultMessageTimeToLive": "PT1H",
    "DuplicateDetectionHistoryTimeWindow": "PT20S",
    "ForwardDeadLetteredMessagesTo": "",
    "ForwardTo": "",
    "LockDuration": "PT1M",
    "MaxDeliveryCount": 10,
    "RequiresDuplicateDetection": false,
    "RequiresSession": true
  }
}
```

3. Rebuild the Service Bus emulator container: `docker compose build sb-emulator`
4. Restart the stack with your desired profile

**Common queue naming pattern:** `local-inthub-{service}-{ingress|egress}`

> [!NOTE]
> **RequiresSession**: Set to `true` when you need guaranteed FIFO (First-In-First-Out) message ordering. Session-enabled queues ensure messages with the same session ID are processed in order. This applies to both the local emulator and Azure Service Bus in production.

### Local SQL Server

A local SQL Server instance is available for development and testing. The container uses Microsoft SQL Server 2022 Express and automatically initialises the `IntegrationHub` database with the required schema.

**Connection Details:**

| Property     | Value                                      |
| ------------ | ------------------------------------------ |
| **Host**     | `localhost`                                |
| **Port**     | `1433`                                     |
| **Database** | `IntegrationHub`                           |
| **Username** | `sa`                                       |
| **Password** | Value of `MSSQL_SA_PASSWORD` in `.secrets` |

**Connection String:**

```
Server=<localhost|sqlserver>,1433;Database=IntegrationHub;UID=sa;PWD=<MSSQL_SA_PASSWORD>;TrustServerCertificate=Yes;Encrypt=No;
```

**What's initialised:**

- Database: `IntegrationHub`
- Schema: `monitoring`
- Table: `monitoring.Message` - stores message tracking data including payloads, timestamps, and workflow identifiers
- Table: `monitoring.MessageReplayQueue` - used for re-sending messages from the Message Store to the Service Bus priority queue, includes a replay id, the message replay status, the message id from the `Message` table and replay batch identifier

**Customising initialisation:**

To modify the database schema or add seed data, edit the SQL script at `sql-scripts/init-db.sql`. The script is executed automatically when the container starts and uses idempotent `IF NOT EXISTS` checks, making it safe to run multiple times.

**Message Store Service SQL configuration:**

The `message-store-service` connects to the local SQL Server using the following environment variables, which are set in `env/message_processing/message-store-service.env`:

| Variable                       | Value               | Description                                                                                                                                      |
| ------------------------------ | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `SQL_SERVER`                   | `sqlserver`         | Hostname of the SQL Server container on the Docker network                                                                                       |
| `SQL_DATABASE`                 | `IntegrationHub`    | Database name                                                                                                                                    |
| `SQL_USERNAME`                 | `sa`                | SQL Server login (system administrator) — must be set together with `MSSQL_SA_PASSWORD`                                                          |
| `MSSQL_SA_PASSWORD`            | _(from `.secrets`)_ | SA password — must be set together with `SQL_USERNAME`; omit both to use Managed Identity                                                        |
| `SQL_ENCRYPT`                  | `No`                | Overrides the default (`Yes`) — disables TLS encryption for the local container (no certificate required)                                        |
| `SQL_TRUST_SERVER_CERTIFICATE` | `Yes`               | (Only relevant when `SQL_ENCRYPT=Yes`.) Overrides the default (`No`) — trusts the self-signed certificate used by the local SQL Server container |

> **Note**: `SQL_USERNAME` and `MSSQL_SA_PASSWORD` must always be set together — providing only one will cause the service to fail at startup with a clear error. Omit both to use Managed Identity (production).

> **Note**: `SQL_ENCRYPT` and `SQL_TRUST_SERVER_CERTIFICATE` are **optional**. The service defaults to `Encrypt=Yes;TrustServerCertificate=No` — the correct secure settings for Azure SQL in production. The sample local env sets `SQL_ENCRYPT=No`, so TLS is disabled and `SQL_TRUST_SERVER_CERTIFICATE` has no effect, but it is provided so that if you enable encryption locally (`SQL_ENCRYPT=Yes`), the client will trust the self-signed certificate from the local SQL Server container.

> **Note**: `MSSQL_SA_PASSWORD` is injected via the `.secrets` file (not `env/message_processing/message-store-service.env`)

**Starting SQL Server:**

The SQL Server container starts automatically when using any profile (e.g., `just start phw-to-mpi` or `docker compose --profile phw-to-mpi up -d`).

### Connecting to SQL Server from Your Machine

You can connect to the local SQL Server instance from your development machine using a SQL client or application. Use the connection details from the table above.

**Using an SQL Client**
Use the connection details in [Local SQL Server](#local-sql-server)

> [!NOTE]
> When connecting programmatically or with certain SQL clients, ensure you specify `DBVERSION_70` in your connection properties. This setting is required to handle XML columns properly, which are used in the `monitoring.Message` table for raw HL7 payloads:
>
> ```
> Server=localhost,1433;Database=IntegrationHub;UID=sa;PWD=<MSSQL_SA_PASSWORD>;TrustServerCertificate=Yes;Encrypt=No;DBVERSION_70
> ```

**Using VS Code with SQL Server Extension:**

1. Install the [SQL Server (mssql)](https://marketplace.visualstudio.com/items?itemName=ms-mssql.mssql) extension in VS Code
2. Open the Command Palette (`Cmd+Shift+P` on macOS) and run: `MS SQL: Add Connection`
3. Create a new connection profile using the connection details from [Local SQL Server](#local-sql-server):
   - **Profile Name**: `MessageStoreDB` (or your preferred name)
   - **Connection Type**: Parameters
   - **Server Name**: `127.0.0.1`
   - **Authentication Type**: SQL Login
   - **Username**: `sa`
   - **Password**: (from `.secrets` file)
   - **Encrypt**: `Mandatory`
   - **Trust Server Certificate**: Checked/Enabled
4. Click **Connect** at the bottom to save and connect to the database
5. The connection will appear in the SQL Server Connections panel and you can query the database directly from VS Code

### macOS-Specific Setup (for running Python services locally)

If you need to run Python-based services locally (such as the message replay job or message store service), follow these additional steps:

#### Installing pyodbc on macOS

1. **Install unixodbc via Homebrew:**

   ```bash
   brew install unixodbc
   ```

2. **Set DYLD_LIBRARY_PATH for non-standard Homebrew installations:**

   If you're using a non-standard Homebrew path, add this to your shell profile (`~/.zshrc` or `~/.bash_profile`):

   ```bash
   export DYLD_LIBRARY_PATH="/path/to/your/homebrew/opt/unixodbc/lib"
   ```

   For example, if your Homebrew is installed in `/Users/test/homebrew/`, set:

   ```bash
   export DYLD_LIBRARY_PATH="/Users/test/homebrew/opt/unixodbc/lib"
   ```

   Then reload your shell:

   ```bash
   source ~/.zshrc
   ```

   > **Note**: If this environment variable is not set correctly, Python unit tests will fail when attempting to import `pyodbc`. If you see an error like `Library not loaded: /opt/homebrew/opt/unixodbc/lib/libodbc.2.dylib`, verify the `DYLD_LIBRARY_PATH` environment variable is configured correctly in your shell profile.

#### Apple Silicon (M series) Mac Setup

If you're using an Apple Silicon (M series) Mac, additional Docker configuration is required because SQL Server containers do not support the native ARM64 architecture:

1. **Open Docker Desktop settings**
2. Navigate to **Settings > General**
3. Under **Virtual machine manager**, select **Apple Virtualisation Framework**
4. Enable the checkbox: **Use Rosetta for x86_64/amd64 emulation on Apple Silicon**
5. Click **Apply & Restart**

This configuration allows Docker to run the SQL Server container using x86/amd64 emulation when building or running locally.

### SSL Certificates (Corporate Networks)

- **For machines on corporate networks**: Configure SSL certificates to allow uv and Docker to work with corporate proxies:

  **For local development (uv sync):**

  ```bash
  # Add to your shell profile (~/.zshrc)
  export SSL_CERT_FILE=/path/to/your/corporate-certificate.pem
  ```

  # Run to refresh ~/.zshrc

  source ~/.zshrc

  **For Docker containers:**
  Provide custom CA certificates if needed (required in some proxied corporate networks): merge them in a single crt (change extension if needed) file and add in every service under `./ca-certs/cacerts.crt` path.

## Startup

### Build and start containers

Profiles:

- phw-to-mpi
- lims-to-mpi
- lims-to-wrrs
- pms-to-mpi
- cav-pms-to-wcrs
- paris-to-mpi
- chemo-to-mpi
- pims-to-mpi
- mosaiq-to-mpi
- wds-to-mpi
- hl7-rest
- risp-to-mpi
- wpas-to-proms
- mpi-to-topic
- topic-mock-receiver
- replay
- dashboard

#### Profiles Reference

Each profile starts a complete integration flow with all required services:

| Profile          | Services Started                                                                            | Use Case                                                                                          |
| ---------------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| **phw-to-mpi**   | phw-hl7-server, phw-hl7-transformer, mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator | PHW (Public Health Wales) to MPI integration flow                                                 |
| **lims-to-mpi**  | hl7-soap-server, lims-mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator | LIMS SOAP HL7 XML ingress (assigning authority 328) to MPI integration flow (no MPI transformer); uses the topic-based mock receiver, mirroring DEV |
| **lims-to-wrrs** | hl7-soap-server, wrrs-idupd-dbsender, mock-db-receiver, sqledge, sb-emulator | LIMS to WRRS SQL database delivery for patient identifier updates and merges (`dbo.prQueueIdUpdate` in `DRS`); a third subscription on the same topic the LIMS server publishes to; the database is the `mock_receivers/db_mock_receiver` SQL Server mock (the sender waits for it to be healthy) |
| **lims-to-trrr** | hl7-soap-server, lims-trrr-nhsid-mapper, lims-trrr-merge-mapper, db_sender_trrr_abmu, mock-db-receiver, sqledge, sb-emulator | LIMS SOAP HL7 XML ingress (assigning authority 328) to TRRR SQL delivery, smoke test. The mappers consume `local-inthub-lims-hl7-input` and publish a JSON request to `local-inthub-lims-trrr-mapped`; one DB writer per board consumes `local-inthub-lims-trrr-<board>-db-sender-sub` (unfiltered; the request type is read from the JSON body) and calls `dbo.spProcessIdUpdate`. Builds the mapper and TRRR sender images, so run `just build lims-to-trrr` before the other `lims-to-trrr-*` profiles. The full fan-out is split across profiles because the Service Bus emulator allows at most 10 concurrent connections. |
| **lims-to-trrr-update** | hl7-soap-server, lims-trrr-nhsid-mapper, six board DB writers (ABMU, ABHB, BCU, CT, CAV, HD), mock-db-receiver, sqledge, sb-emulator | NHS-ID updates (A31/A40) to all six boards via `dbo.spProcessIdUpdate` |
| **lims-to-trrr-merge** | hl7-soap-server, lims-trrr-merge-mapper, six board DB writers (ABMU, ABHB, BCU, CT, CAV, HD), mock-db-receiver, sqledge, sb-emulator | Merges (A40) to all six boards via `dbo.spProcessIdUpdate` |
| **lims-to-trrr-mllp** | hl7-soap-server, lims-trrr-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator | The parallel MLLP copy of LIMS messages to the topic-based mock receiver |
| **pms-to-mpi** | pms-hl7-server, pms-mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator             | PMS HL7 (MLLP, port 2585) ingress to MPI integration flow (no transformer yet)                              |
| **cav-pms-to-wcrs** | pms-hl7-server, wcrs-idupd-dbsender, mock-db-receiver, sb-emulator | CAV PMS ADT^A40 merges (assigning authority 140) to WCRS: subscription `local-inthub-pms-wcrs-sender-sub` on the PMS topic (filter `MessageType = 'A40' AND SourceSystem = '140'`) calls `dbo.spUpdateIdentifier` in the mock `NDR` database; results land in `NDR.dbo.IdentifierUpdate`. Send `just send ./sample_messages/cav-pms-to-wcrs.sample.hl7 2585` |
| **paris-to-mpi** | cav-paris-hl7-server, paris-mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator | Paris healthcare system to MPI integration flow (no transformation); uses a dedicated topic/subscription-based sender (paris-mpi-hl7-sender), mirroring Mosaiq/LIMS/PHW's pattern, not the shared queue-based mpi-hl7-sender |
| **chemo-to-mpi** | chemo-hl7-server, chemo-hl7-transformer, mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator | Chemocare system to MPI integration flow                                                          |
| **pims-to-mpi**  | pims-hl7-server, pims-hl7-transformer, pims-hl7-sender, lookup-service, cosmos-emulator, mpi-hl7-topic-mock-receiver, bus-watch, sb-emulator | PIMS (Patient Information Management System) to MPI integration flow                              |
| **mosaiq-to-mpi** | mosaiq-hl7-server, mosaiq-mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator          | Mosaiq oncology system to MPI integration flow (no transformation); uses a dedicated topic/subscription-based sender (mosaiq-mpi-hl7-sender), mirroring LIMS/PHW's pattern, not the shared queue-based mpi-hl7-sender |
| **wds-to-mpi**   | wds-hl7-server, mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator                    | WDS to MPI integration flow (no transformation)                                                   |
| **hl7-rest**     | risp-hl7-rest-server, rest-hl7-server, sb-emulator                                          | Starts the standalone REST-based HL7 servers on their own (no transformer/sender/receiver) for ad-hoc REST ingress testing; **not** a complete integration flow |
| **risp-to-mpi**  | risp-hl7-rest-server, core-reference-hl7-transformer, risp-mpi-hl7-sender, mpi-hl7-topic-mock-receiver, sb-emulator | RISP HL7-over-REST ingress to MPI integration flow (WRDS-based PID field translation via core-reference-hl7-transformer, also fans out to WRRS) |
| **risp-to-wrrs** | risp-hl7-rest-server, wrrs-stmsg-dbsender, mock-db-receiver, sqledge, sb-emulator | RISP HL7-over-REST ingress to WRRS SQL database delivery (stored procedure `dbo.prQueueMessage` in `DRS`); the database is the `mock_receivers/db_mock_receiver` SQL Server mock (see its README for scenarios) |
| **wpas-to-proms** | wpas-rest-server, proms-fhir-transformer, fhir-sender, http-mock-receiver, bus-watch, sb-emulator | WPAS XML (`POST /ingest` on port 8084) → FHIR message Bundle → Promptly. `http-mock-receiver` (host port 8086) mocks Promptly's async `$process-message` API; set `Bundle.id` to `mock-…` to trigger failure scenarios (see `mock_receivers/http_mock_receiver/README.md`) |
| **wds-to-cdr** | wds-hl7-server, wds-cdr-coreref-transformer, wds-cdr-sender, http-mock-receiver, bus-watch, sb-emulator | WDS A28/A31 HL7 → WRDS core reference translation → Apigee CDR HL7v2 API (base64 JSON wrapper). `http-mock-receiver` (host port 8086) mocks both `/auth/oauth/v0/token` and `/cdr/hl7v2/v0` |
| **mpi-to-topic** | mpi-hl7-server, mpi-hl7-chemo-sender, mpi-hl7-topic-mock-receiver                           | MPI to outbound SWW Chemocare integration flow                                                    |
| **topic-mock-receiver** | mpi-hl7-topic-mock-receiver, sb-emulator                                             | Standalone topic-publishing HL7 mock receiver (hl7_topic_mock_receiver), the MLLP target for every flow; runs independently for verification |
| **queue-mock-receiver** | mpi-hl7-mock-receiver, sb-emulator                                               | Legacy queue-based HL7 mock receiver (hl7_mock_receiver); not used by any flow, opt-in only |
| **dashboard**    | cosmos-emulator                                                                              | Azure Cosmos DB emulator backing the NOC dashboard, which is run on the host via `uv run flask`   |

Note that `sb-emulator` and `sqledge` have no profile and always start with any profile. Most integration flows (excluding DB/TRRR profiles that stay within the Service Bus emulator's 10-connection limit, `hl7-rest`, `topic-mock-receiver`, `lookup`, and `dashboard`) also start `bus-watch` (`http://localhost:8080`) for inspecting queue contents.

#### Environment Files Reference

Each service is configured via a corresponding `.env` file in the `local/` directory:

| File                          | Configures                  | Key Variables                                                                         |
| ----------------------------- | --------------------------- | ------------------------------------------------------------------------------------- |
| **env/servers/phw-hl7-server.env**        | PHW HL7 Server              | `PORT=2575`, `EGRESS_QUEUE_NAME`, `HL7_VALIDATION_FLOW=phw`                           |
| **env/servers/lims-soap-hl7-server.env**  | HL7 SOAP Server             | `PORT=8080`, `SOAP_ENDPOINT_PATH=/soap`, `ALLOWED_ASSIGNING_AUTHORITIES=328`           |
| **env/transformers/phw-hl7-transformer.env**   | PHW Transformer             | `INGRESS_QUEUE_NAME`, `EGRESS_QUEUE_NAME`, `WORKFLOW_ID=phw-to-mpi`                   |
| **env/servers/cav-paris-hl7-server.env**  | Paris HL7 Server            | `PORT=2577`, `EGRESS_TOPIC_NAME`, `EGRESS_SESSION_ID`, `HL7_VALIDATION_FLOW=paris`     |
| **env/servers/mosaiq-hl7-server.env**     | Mosaiq HL7 Server           | `PORT=2583`, `EGRESS_TOPIC_NAME`, `EGRESS_SESSION_ID`, `HL7_VALIDATION_FLOW=mosaiq`    |
| **env/servers/chemo-hl7-server.env**      | Chemocare HL7 Server        | `PORT=2578`, `EGRESS_QUEUE_NAME`, `HL7_VALIDATION_FLOW=chemo`                         |
| **env/transformers/chemo-hl7-transformer.env** | Chemocare Transformer       | `INGRESS_QUEUE_NAME`, `EGRESS_QUEUE_NAME`, `WORKFLOW_ID=chemocare-to-mpi`             |
| **env/servers/pims-hl7-server.env**       | PIMS HL7 Server             | `PORT=2579`, `EGRESS_TOPIC_NAME`, `HL7_VALIDATION_FLOW=pims`                          |
| **env/senders/pms-mpi-hl7-sender.env**    | PMS MPI HL7 Sender          | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID=pms-to-mpi`    |
| **env/servers/pms-hl7-server.env**        | PMS HL7 Server              | `PORT=2585`, `EGRESS_TOPIC_NAME`, `SENDING_APP=140`, `HL7_VALIDATION_FLOW=phw`        |
| **env/transformers/pims-hl7-transformer.env**  | PIMS Transformer            | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `EGRESS_TOPIC_NAME`, `WORKFLOW_ID=pims-to-mpi`, `REFERENCE_DATA_API_BASE_URL`                  |
| **env/servers/wds-hl7-server.env**        | WDS HL7 Server              | `PORT=2582`, `EGRESS_QUEUE_NAME`, `HL7_VALIDATION_FLOW=wds`                           |
| **env/message_processing/message-store-service.env** | Message Store Service       | `INGRESS_QUEUE_NAME`, `SQL_SERVER`, `SQL_DATABASE`                                    |
| **env/message_processing/message-replay-job.env**    | Message Replay Job          | `REPLAY_BATCH_ID`, `PRIORITY_QUEUE_NAME`, `SQL_SERVER`, `SQL_DATABASE`                |
| **env/senders/mpi-hl7-sender.env**        | MPI HL7 Sender              | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver`, `MAX_MESSAGES_PER_MINUTE=30` |
| **env/senders/risp-mpi-hl7-sender.env**   | RISP HL7 Sender             | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver` |
| **env/mock_receivers/mpi-hl7-mock-receiver.env** | MPI Mock Receiver (legacy queue-based; `queue-mock-receiver` profile only) | `PORT=2576`, `EGRESS_QUEUE_NAME`                             |
| **env/mock_receivers/mpi-hl7-topic-mock-receiver.env** | MPI Topic Mock Receiver (MLLP destination for all local flows) | `PORT=2581`, `EGRESS_TOPIC_NAME`, `EGRESS_SESSION_ID` |
| **env/senders/mpi-hl7-chemo-sender.env**   | MPI HL7 Subscription Sender | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver` |
| **env/senders/lims-mpi-hl7-sender.env**    | LIMS HL7 Subscription Sender | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver` |
| **env/senders/wrrs-idupd-dbsender.env** | WRRS QueueIdUpdate DB Sender | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `DB_SERVER`, `DB_NAME`, `DB_STORED_PROCEDURE`, `DB_PROCEDURE_TYPE`, `SOURCE_SYSTEM` |
| **env/senders/wcrs-idupd-dbsender.env** | WCRS ID Update DB Sender (CAV PMS) | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `DB_NAME=NDR`, `DB_STORED_PROCEDURE=dbo.spUpdateIdentifier`, `DB_PROCEDURE_TYPE=update_identifier`, `SOURCE_SYSTEM=140` |
| **env/senders/lims-trrr-hl7-sender.env**   | LIMS TO TRRR HL7 Sender      | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver`, `WORKFLOW_ID=lims-to-trrr`, `PEER_SERVICE=TRRR` |
| **env/senders/mosaiq-mpi-hl7-sender.env**  | Mosaiq To MPI HL7 Sender     | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver` |
| **env/senders/paris-mpi-hl7-sender.env**   | Paris To MPI HL7 Sender      | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `RECEIVER_MLLP_HOST=mpi-hl7-topic-mock-receiver` |
| **env/senders/wrrs-stmsg-dbsender.env**    | WRRS STMSG DB Sender         | `INGRESS_TOPIC_NAME`, `INGRESS_SUBSCRIPTION_NAME`, `INGRESS_SESSION_ID`, `DB_SERVER`, `DB_NAME`, `DB_STORED_PROCEDURE` |

> **Note**: All services share the same Service Bus connection string which is configured to use the local emulator.

#### PIMS reference-data lookup service

The PIMS transformer enriches four PID fields (gender, marital status, ethnic group and NHS number
status) by resolving each source code against the `pims_to_mpi_codes` table of the `lookup_service`
(composite key `code_type` + `pims_code`, seeded from `local/lookup-seed`). The `pims-to-mpi` flow
needs it reachable before PIMS messages can be transformed.

1. `lookup-service` and `cosmos-emulator` are included in the `pims-to-mpi` profile (and can also be
   started on their own with `docker compose --profile lookup up -d`).
2. The PIMS transformer reaches it via `REFERENCE_DATA_API_BASE_URL` in
   `env/transformers/pims-hl7-transformer.env`, which defaults to `http://lookup-service:8080`.
3. To use a lookup service running elsewhere (for example on your host via `host.docker.internal`, which
   the Compose file maps on Linux), create an untracked
   `env/transformers/pims-hl7-transformer.local.env` to override `REFERENCE_DATA_API_BASE_URL` without
   changing the shared config. It is loaded automatically when present and ignored by git.


The profile flag can be repeated to start multiple profiles or if you want to enable all profiles at the same time, you can use the flag --profile "\*"

```
docker compose --profile <profile-name> up -d
```

### Review logs

You can view logs from whole stack with:

```
docker compose logs -f
```

or from selected container

```
docker compose logs -f ${CONTAINER_NAME}
```

### Rebuilding Containers

If you make changes to a service after the containers have previously been
built, you may need to rebuild the containers in order for those changes to be
incorporated:

```
docker compose --profile <profile-name> build
```

Then re-start the containers as per [Build and start containers](#build-and-start-containers)

### Interact with Azure Service Bus emulator

You can connect to Azure Service Bus emulator from the local machine using following connection string:

```
"Endpoint=sb://127.0.0.1;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
```

### Using Python MLLP Send to test

**Pre-requisites**

- [python-hl7](https://pypi.org/project/hl7/) installed locally
- Docker containers need to be running with the profile of the service(s) desired - see [Build and start containers](#build-and-start-containers)

**Steps**

- Install python-hl7 e.g. `pip install hl7` - see [python-hl7 docs](https://python-hl7.readthedocs.io/en/latest/#install)
- Create a `.hl7` file to contain the HL7 message to be sent (or use the `phw-to-mpi.sample.hl7` example file in `local/sample_messages/`)
- Run `mllp_send` with the `.hl7` file e.g. `mllp_send --loose --file /sample_messages/phw-to-mpi.sample.hl7 --port 2575 127.0.0.1`
- Check the Docker logs to show whether the request succeeded.

See [mllp_send](https://python-hl7.readthedocs.io/en/latest/mllp_send.html) for more info.

### Using the HAPI test panel to connect to the Service Bus Emulator (macOS)

**Pre-requisites**

- openjdk - install either standalone or (better) using sdkman to manage java versions
- Docker containers need to be running with the profile of the service(s) desired - see [Build and start containers](#build-and-start-containers)

**Steps**

1. Download the latest **hapi-dist-[version]-testpanel.tar.gz** release from https://github.com/hapifhir/hapi-hl7v2/releases
2. Unpack.
3. Navigate to the dir where it was unpacked using the terminal.
4. run `bash testpanel.sh`
5. HAPI TestPanel should launch.
6. On the left hand side under **Sending Connections** click on the plus sign ⊕
7. using PHW as an example (adjust port number for other services):

- select Single Port MLLP
- set the port number to 2575
- Click Start to test the connection - you should see `Successfully connected to localhost:2575` in the log.

8. On the left hand side under **Messages** click on the plus sign ⊕ to create a new message with the desired HL7 version and message type.

9. At the top of the window set the sending connection to the one created prior using the **Send** dropdown and click the green Send button located to the right.

10. Logs would show whether your request succeeded.

### Running the Message Replay Job

The message replay job allows you to re-send messages from the Message Store to the Service Bus priority queue. This is useful for operational support when messages need to be reprocessed.

For detailed setup and execution instructions, see [MESSAGE_REPLAY.md](../docs/MESSAGE_REPLAY.md).

### Stopping the stack

To terminate the containers you can proceed with the following command in the `/local` directory:

```
just stop
```

or its equivalent:

```
docker compose --profile "*" down
```

## Using Just

There is a `justfile` to streamline common tasks for local development using [Just](https://github.com/casey/just), a modern command runner.

### Installation

Install Just, see the [Just installation guide](https://github.com/casey/just#installation).

### Available Commands

Execute `just --list` to see all available commands. Key commands include:

```
  install          Install Python dependencies (hl7).
  secrets          Generate the .secrets file.
  build <profile>  Build (or rebuild) Docker containers for a profile.
  start <profile>  Start Docker containers for a profile.
  send <file> [port=<port>]  Send a HL7 message (default port: 2575).
  logs [service]   Follow logs from services (all or specific service).
  stop             Stop all Docker containers.
  run [profile]    Complete setup: install, generate secrets, and optionally start services.
  restart <profile> Rebuild and restart services.
  clean            Stop all containers and remove secrets file.
```

Examples:

```bash
  just start phw-to-mpi
  just send ./sample_messages/phw-to-mpi.sample.hl7
  just send ./sample_messages/chemocare-to-mpi.sample.hl7 2578
  just logs mpi-hl7-topic-mock-receiver
  just stop
  just build phw-to-mpi
  just run phw-to-mpi     # Complete setup and start in one command
```

## DevContainer Usage

It is possible to run 'locally` using GitHub Dev Containers:

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/DHCW-Digital-Health-and-Care-Wales/Integration-Hub-Beta/?quickstart=1)

Note: It can take a few minutes to fully launch Codespaces the first time, but
is faster on subsequent launches as the environment is then cached.

This provides:

- A pre-configured VS Code environment (with useful extensions installed - such as Container Management)
- Ability to work in a 'Browser` based UI e.g. via Edge/Chrome or the desktop VS Code application.
- A virtual development environment, removing the need to install any software locally.
- Access to a Linux `Terminal` with `Docker` and `Just` installed to manage containers.
- The ability to run and test the whole system.

### Quick Start with DevContainer

Once you have successfully launched a Codespace:

1. **Just is automatically installed** in the DevContainer (no manual installation needed)
2. **Discover available commands**: Run `just --list` to see all available commands
3. **Quick start**: Run `just run phw-to-mpi` to install dependencies, generate secrets, and start services in one command
4. **Manual setup** (if preferred):
   - Install dependencies: `just install`
   - Generate secrets: `just secrets`
   - Start a profile: `just start <profile-name>`

For more details, see [Using Just](#using-just).
