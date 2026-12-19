# Design Plan: demo AI

## 1. Architecture Overview
- **Design Summary**: Implements a production-grade Android system service (`DemoService.java`) exposing an AIDL interface (`IDemoService.aidl`) with client callback registration via `IDemoCallback.aidl`.
- **Key Architectural Decisions & Trade-Offs**:
  - **RemoteCallbackList & DeathRecipient**: Utilizes `RemoteCallbackList` for thread-safe multi-client callback tracking and automatic process death cleanup (`IBinder.DeathRecipient`), eliminating manual hash map synchronization and dead client leaks.
  - **Asynchronous Dispatch Handler**: Offloads event dispatches to a dedicated background `Handler` thread (`HandlerThread`) to prevent blocking Binder transaction threads or causing system server ANRs, complying with `aidl_binder_parcelable_rule.md` and `thread_safety_concurrency_rule.md`.
  - **Clean Code & Separation**: Follows Telua Clean Code standards (`thread_safety_concurrency_rule.md`, `method_length_and_file_structure_rule.md`) ensuring robust state management, safe iteration, and deadlock-free callback dispatches.

## 2. Requirement & End-to-End Flowchart (Mermaid)
```mermaid
flowchart TD
    Start["Client Invokes AIDL Request"] --> Validate{"Validate Permission & Parameters"}
    Validate -->|"Invalid / Denied"| Err["Throw SecurityException / RemoteException"]
    Validate -->|"Valid"| Route{"Request Type?"}
    Route -->|"Register Callback"| Reg["RemoteCallbackList.register() & Link Death"]
    Route -->|"Unregister Callback"| Unreg["RemoteCallbackList.unregister()"]
    Route -->|"Trigger Demo Event"| Dispatch["Post Task to Worker HandlerThread"]
    Reg --> Done["Return Status / Success"]
    Unreg --> Done
    Dispatch --> Notify["Iterate RemoteCallbackList.beginBroadcast() & Notify Clients"]
    Notify --> FinishBroadcast["RemoteCallbackList.finishBroadcast()"]
    FinishBroadcast --> Done
```

## 3. Detailed Component Diagram (Mermaid)
```mermaid
flowchart LR
    subgraph ClientLayer["Client / Test Layer"]
        App["DemoClient / DemoServiceTest"]
    end
    subgraph ServiceLayer["Service & IPC Layer"]
        Svc["DemoService (Binder Stub)"]
        Cb["IDemoCallback (oneway)"]
    end
    subgraph CoreLayer["Core & Dispatch Layer"]
        RCL["RemoteCallbackList<IDemoCallback>"]
        Worker["Worker HandlerThread & Handler"]
    end
    App -->|"AIDL Call: registerCallback / triggerEvent"| Svc
    Svc -->|"Manage Binder & Death"| RCL
    Svc -->|"Post Async Task"| Worker
    Worker -->|"beginBroadcast / getBroadcastItem"| RCL
    RCL -.->|"oneway callback"| Cb
    Cb -.->|"Client Event Received"| App
```

## 4. Class Diagram (Mermaid)
```mermaid
classDiagram
    class IDemoCallback {
        <<interface>>
        +onDemoEvent(int eventId, String message)
    }
    class IDemoService {
        <<interface>>
        +registerCallback(IDemoCallback callback) void
        +unregisterCallback(IDemoCallback callback) void
        +triggerDemoEvent(int eventId, String message) void
    }
    class DemoService {
        -RemoteCallbackList~IDemoCallback~ mCallbackList
        -HandlerThread mWorkerThread
        -Handler mWorkerHandler
        +onBind(Intent intent) IBinder
        +registerCallback(IDemoCallback callback) void
        +unregisterCallback(IDemoCallback callback) void
        +triggerDemoEvent(int eventId, String message) void
        -dispatchToClients(int eventId, String message) void
        +onDestroy() void
    }
    class DemoServiceTest {
        -DemoService mService
        +testRegisterCallback() void
        +testAsyncCallbackDispatch() void
        +testClientDeathCleanup() void
    }
    IDemoService <|.. DemoService
    DemoService --> RemoteCallbackList
    DemoService --> HandlerThread
    DemoServiceTest --> DemoService
```

## 5. Sequence Diagrams (Mermaid)
### A. Happy Path: Callback Registration & Async Dispatch Flow
```mermaid
sequenceDiagram
    autonumber
    actor Client as DemoClient
    participant Service as DemoService
    participant RCL as RemoteCallbackList
    participant Worker as Worker HandlerThread
    participant Cb as IDemoCallback (oneway)

    Client->>Service: registerCallback(callback)
    activate Service
    Service->>RCL: register(callback)
    Note over Service,RCL: RemoteCallbackList automatically handles linkToDeath
    Service-->>Client: Success
    deactivate Service

    Client->>Service: triggerDemoEvent(eventId, message)
    activate Service
    Service->>Worker: post(Runnable dispatchTask)
    Service-->>Client: Return immediately (non-blocking)
    deactivate Service

    activate Worker
    Worker->>RCL: beginBroadcast()
    RCL-->>Worker: count (N clients)
    loop For each client
        Worker->>RCL: getBroadcastItem(i)
        Worker->>Cb: onDemoEvent(eventId, message) [oneway]
    end
    Worker->>RCL: finishBroadcast()
    deactivate Worker
```

### B. Edge Case / Concurrency Flow: Client Death Cleanup
```mermaid
sequenceDiagram
    autonumber
    participant Client as DemoClient Process
    participant Service as DemoService
    participant RCL as RemoteCallbackList
    participant Worker as Worker HandlerThread

    Note over Client: Client process crashes unexpectedly
    Client--)Service: Binder connection drops (DeathRecipient triggered)
    Note over Service,RCL: RemoteCallbackList removes dead client automatically
    
    Service->>Worker: triggerDemoEvent(eventId, message)
    activate Worker
    Worker->>RCL: beginBroadcast()
    Note over RCL: Dead client is filtered out of broadcast list
    RCL-->>Worker: count (Active clients only)
    Worker->>RCL: finishBroadcast()
    deactivate Worker
```
