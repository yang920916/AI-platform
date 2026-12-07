"""Domain exception classes. Mapped to HTTP responses only in main.py (via
@app.exception_handler(...)), never inside the service/repo modules -- keeps
snapshot_service.py/query_service.py/collections_repo.py free of any FastAPI
import, a clean layering boundary."""


class HashMismatchError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class GenerationConflictError(Exception):
    def __init__(self, generation: int, received_generation: int):
        super().__init__(f"generation {generation} already recorded with a different manifest hash")
        self.generation = generation
        self.received_generation = received_generation


class StaleGenerationError(Exception):
    def __init__(self, generation: int, received_generation: int):
        super().__init__(f"generation {generation} is not greater than received_generation {received_generation}")
        self.generation = generation
        self.received_generation = received_generation


class IndexNotReadyError(Exception):
    def __init__(self, active_generation: int | None, received_generation: int):
        super().__init__("requested generation is ahead of the currently active generation")
        self.active_generation = active_generation
        self.received_generation = received_generation


class CallerStaleError(Exception):
    def __init__(self, active_generation: int, received_generation: int):
        super().__init__("caller's required_generation/manifest hash no longer matches the active generation")
        self.active_generation = active_generation
        self.received_generation = received_generation
