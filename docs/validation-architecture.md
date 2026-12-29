# Validation architecture

## How Forge CI evaluates code

Both language families use the same quality interface. The following
comparison shows the full validation objectives, not a fixed execution order.

| Quality objective | Python | C / C++ |
| --- | --- | --- |
| Formatting | Ruff format --check | clang-format --dry-run --Werror |
| Static analysis | Ruff check, strict mypy | Compiler diagnostics, clang-tidy |
| Build | Python package build (libraries) | CMake, GCC or Clang |
| Unit tests | pytest | CTest |
| Documentation | Configured documentation validators, Doxygen | Optional Doxygen validation |
| Additional policy | Configured architecture and module-size checks | Compiler/configuration/sanitizer matrix |
| Result | Aggregate required checks | Aggregate required variants and checks |

<p class="forge-diagram-legend">Arrows show validation order. The language decision selects the Python or native stages.</p>

```mermaid
flowchart TB
    A["Exact revision + forge-ci.toml"] --> B{"Language"}
    subgraph PY["Python"]
        direction TB
        P1["Ruff: lint and format"] --> P2["mypy: types"]
        P2 --> P3["pytest: tests"]
        P3 --> P4["Package build if required"]
        P4 --> P5["Configured documentation and policy"]
    end
    subgraph CPP["C / C++"]
        direction TB
        C1["clang-format: format"] --> C2["CMake + compiler: build"]
        C2 --> C3["clang-tidy: analysis"]
        C3 --> C4["CTest: tests"]
        C4 --> C5["Optional Doxygen"]
    end
    B --> PY
    B --> CPP
    PY --> G["Aggregate required results"]
    CPP --> G
    G --> R["PASS or FAIL"]
```

<div class="mermaid-legend">
Legend: rectangles are quality stages; diamond is language selection;
arrows show conceptual progression. Mixed projects require both paths.
Python stage order is policy-dependent; hosted Python jobs may run in parallel.
Native build, analysis and tests repeat for each configured variant.
</div>

### Python validation sequence

```mermaid
sequenceDiagram
    participant U as Developer / CI
    participant F as Forge CI
    participant T as Python tools
    U->>F: validate
    F->>F: Read policy and construct stage plan
    opt Strict policy
        F->>T: Check dependencies
        T-->>F: Result
    end
    loop Configured stages
        F->>T: Ruff / mypy / pytest / build / docs
        T-->>F: Exit status
    end
    F-->>U: Validation result
```

### Native validation sequence

```mermaid
sequenceDiagram
    participant U as Developer / CI
    participant F as Forge CI
    participant T as Native tools
    U->>F: validate
    F->>F: Read native policy and expand matrix
    F->>T: clang-format check
    T-->>F: Result
    loop Each variant, if formatting passes
        F->>T: CMake configure and build
        T-->>F: Result and compilation database
        opt Build passed
            F->>T: clang-tidy
            T-->>F: Result
            opt Analysis passed
                F->>T: CTest
                T-->>F: Result
            end
        end
    end
    opt Matrix passed and documentation configured
        F->>T: Doxygen validation
        T-->>F: Result
    end
    F-->>U: Aggregate validation result
```

### Centralized execution

```mermaid
sequenceDiagram
    participant D as Dispatch
    participant F as Forge CI authorization
    participant V as VPS
    participant H as Hosted Ubuntu
    D->>F: Repository, branch, expected SHA
    F->>F: Authorize and verify revision / language
    alt Python
        F->>V: Static quality checks
        V-->>F: Result
        F->>H: Required hosted validation jobs
        H-->>F: Results
    else C / C++ or mixed
        F->>H: Native workflow at exact SHA
        H->>H: Provision tools and isolated environment
        H->>H: Validate native or mixed policy
        H-->>F: Result
    end
    F->>F: Aggregate required results
    F-->>D: Gate result
```

These sequences summarize read-only full validation. Failed prerequisites
prevent dependent stages from running. Publication of Python corrections is a
separate authorized path. Native correction publication is disabled.
Centralized native consumer runtime verification remains pending.

