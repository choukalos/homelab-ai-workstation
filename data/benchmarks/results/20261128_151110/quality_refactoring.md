# Quality Test: Refactoring
## Prompt
Refactor Python class to use dependency injection...

## Output

```python
<think>
The user wants me to refactor a Python class to use dependency injection (DI) instead of hardcoded dependencies. Let me analyze the current code:

1. **Hardcoded dependencies:**
   - SMTP host/port (configuration)
   - PostgreSQLConnection (database)
   - RedisClient (cache)

2. **Issues to address:**
   - Dependencies are created inside `__init__` (tight coupling)
   - SQL injection vulnerability (string concatenation for user_id, f-string for template)
   - No abstraction/interfaces for dependencies
   - Configuration is hardcoded

3. **Refactoring approach:**
   - Accept dependencies via constructor parameters (constructor injection)
   - Create abstract interfaces/protocols for the dependencies
   - Use parameterized queries to fix SQL injection
   - Extract configuration
   - Keep the class focused on its responsibility

Let me write a clean, well-structured refactoring with:
- Abstract base classes (ABCs) for DB, Cache, and Email transport
- Constructor injection
- Parameterized queries (fixing SQL injection)
- Configuration as a separate concern
- Type hints for clarity
</think>

# Refactored `EmailService` with Dependency Injection

## Key Problems in the Original

| Issue | Location |
|---|---|
| Tight coupling to concrete classes | `PostgreSQLConnection(...)`, `RedisClient(...)` |
| Hardcoded config | `"smtp.example.com"`, `"localhost"`, ports |
| **SQL injection** | String concatenation / f-strings in queries |
| No testability | Can't swap DB/cache in unit tests |

## Refactored Code

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


# ── Abstract interfaces (the "contracts") ──────────────────────────────

class Database(ABC):
    @abstractmethod
    def query(self, sql: str, params: tuple = ()) -> dict[str, Any]: ...

    @abstractmethod
    def fetch_all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]: ...


class Cache(ABC):
    @abstractmethod
    def get(self, key: str) -> str | None: ...

    @abstractmethod
    def set(self, key: str, value: str, ttl: int = 0) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...


class EmailTransport(ABC):
    @abstractmethod
    def send(self, to: str, subject: str, body: str) -> None: ...


# ── Configuration (injected, not hardcoded) ───────────────────────────

@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    username: str
    password: str


# ── Concrete implementations (live in their own modules in real code) ─

class PostgreSQLDatabase(Database):
    def __init__(self, host: str, port: int, db_name: str):
        self._conn = self._connect(host, port, db_name)

    def query(self, sql: str, params: tuple = ()) -> dict[str, Any]:
        # Parameterized query — no string concatenation
        ...

    def fetch_all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        ...


class RedisCache(Cache):
    def __init__(self, host: str, port: int):
        self._client = self._connect(host, port)

    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ttl: int = 0) -> None: ...
    def exists(self, key: str) -> bool: ...


class SmtpEmailTransport(EmailTransport):
    def __init__(self, config: SmtpConfig):
        self._config = config

    def send(self, to: str, subject: str, body: str) -> None:
        ...


# ── The refactored service ────────────────────────────────────────────

class EmailService:
    """
    All dependencies are injected via the constructor.
    The class depends only on abstract interfaces, not concrete classes.
    """

    def __init__(
        self,
        db: Database,
        cache: Cache,
        transport: EmailTransport,
    ):
        self._db = db
        self._cache = cache
        self._transport = transport

    def send_notification(self, user_id: int, template: str) -> None:
        # ✅ Parameterized query — prevents SQL injection
        user = self._db.query(
            "SELECT * FROM users WHERE id = %s",
            (user_id,),
        )

        cache_key = f"template:{template}"

        if self._cache.exists(cache_key):
            content = self._cache.get(cache_key)
        else:
            # ✅ Parameterized query — prevents SQL injection
            content = self._db.query(
                "SELECT content FROM templates WHERE name = %s",
                (template,),
            )
            self._cache.set(cache_key, content, ttl=3600)

        self._transport.send(
            to=user["email"],
            subject=template,
            body=content,
        )
```

## Wiring It Up (Composition Root)

The **only** place that knows about concrete classes is the application entry point:

```python
# main.py  — the composition root
def create_app() -> EmailService:
    db        = PostgreSQLDatabase("localhost", 5432, "myapp")
    cache     = RedisCache("localhost", 6379)
    smtp      = SmtpEmailTransport(SmtpConfig(
        host="smtp.example.com",
        port=587,
        username="user",
        password="secret",
    ))
    return EmailService(db=db, cache=cache, transport=smtp)
```

## Unit Testing Becomes Trivial

```python
class FakeCache(Cache):
    def __init__(self):
        self._store: dict[str, str] = {}
    def get(self, key):        return self._store.get(key)
    def set(self, key, v, ttl=0): self._store[key] = v
    def exists(self, key):     return key in self._store


class FakeDB(Database):
    def __init__(self, rows): self._rows = rows
    def query(self, sql, params=()): return self._rows


def test_send_notification_uses_cache():
    cache = FakeCache()
    cache.set("template:welcome", "Hello!")

    db = FakeDB({"id": 1, "email": "alice@example.com"})
    transport = FakeEmailTransport()

    svc = EmailService(db=db, cache=cache, transport=transport)
    svc.send_notification(user_id=1, template="welcome")

    assert transport.sent[0]["to"] == "alice@example.com"
    assert transport.sent[0]["body"] == "Hello!"
```

## What Changed and Why

1. **Constructor injection** – `EmailService` receives its collaborators; it never instantiates them.
2. **Abstract interfaces (`ABC`)** – the service depends on *behaviour contracts*, not on `PostgreSQLConnection` / `RedisClient`. Swapping to MySQL, Memcached, or SendGrid requires zero changes to `EmailService`.
3. **Parameterized queries** – `%s` placeholders replace string concatenation, closing the SQL-injection hole.
4. **`SmtpConfig` dataclass** – configuration is a first-class, injectable value object (read from env vars, a vault, etc. in production).
5. **`EmailTransport` abstraction** – the "send email" side-effect is isolated behind an interface, making the service testable without a real SMTP server.
6. **Composition root** – concrete wiring lives in exactly one place (`create_app`), keeping the rest of the codebase decoupled.

If you later adopt a DI framework (e.g. `dependency-injector`, `python-inject`, or FastAPI's `Depends`), the interfaces stay the same — you just replace the manual wiring in `create_app` with container registrations.
```
