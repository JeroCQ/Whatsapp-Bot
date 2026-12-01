"""Brand-local Gemini calls with bounded acquisition, requests and retry waits."""

import math
import random
import time
from contextlib import contextmanager
from uuid import uuid4

from google.genai import types

from gemini_errors import gemini_error_status_code
from gemini_retry import call_gemini_with_retry
from chatty_context import current_context, processing_scope, resolve_context


class GeminiOperationTimeout(RuntimeError):
    """The operation budget expired; another provider attempt must not start."""


@contextmanager
def meter_gemini_attempt(operation, model_name, attempt_index, *, trace_id):
    context = current_context()
    if context is None and model_name:
        from central_runtime_client import metadata
        if metadata().get("mode") == "central":
            try:
                from config import config
                from database import supabase
                context = resolve_context(config, config.BUSINESS_ID, str(config.WA_PHONE_NUMBER_ID),
                                          "system:" + operation, trace_id, supabase.legacy)
            except Exception:
                context = None
    if not context or not context.collector or not model_name:
        yield None
        return
    with processing_scope(context), context.collector.attempt(
        business_id=context.business_id, conversation_id=context.phone_number, turn_id=context.turn_id,
        attempt_index=attempt_index, purpose=operation, model_name=model_name,
    ) as observation:
        yield observation


def run_gemini(
    operation,
    generate,
    *,
    semaphore,
    model_name=None,
    fallback=None,
    request_timeout_seconds=20,
    operation_timeout_seconds=60,
    attempts=3,
    base_seconds=1,
    max_seconds=8,
    jitter_seconds=0.5,
    sleep=time.sleep,
    monotonic=time.monotonic,
    uniform=random.uniform,
):
    """Pass fresh HttpOptions to each permitted attempt.

    The budget includes semaphore contention and backoff. Request timeouts are
    clipped to its remaining value; HTTPX applies them to individual network
    phases, so they cannot guarantee interruption at an absolute wall-clock
    deadline while a request is already in flight. An optional (model, generate)
    fallback can occupy one existing retry slot after a provider 5xx.
    """
    limits = (request_timeout_seconds, operation_timeout_seconds)
    if any(not math.isfinite(value) or value <= 0 for value in limits):
        raise ValueError("Gemini timeout limits must be finite and positive")
    deadline = monotonic() + operation_timeout_seconds
    attempt_index = 0
    trace_id = str(uuid4())
    remaining_fallback = fallback
    primary_failure = None

    def remaining_budget():
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise GeminiOperationTimeout("gemini_operation_budget_exhausted")
        return remaining

    def limited_call():
        nonlocal attempt_index, remaining_fallback, primary_failure
        if not semaphore.acquire(timeout=remaining_budget()):
            raise GeminiOperationTimeout("gemini_concurrency_wait_expired")
        try:
            request_seconds = min(request_timeout_seconds, remaining_budget())
            options = types.HttpOptions(
                timeout=max(1, int(request_seconds * 1000)),
                retry_options=types.HttpRetryOptions(attempts=1),
            )
            attempt_index += 1
            active_model, active_generate = model_name, generate
            fallback_for = primary_failure
            if fallback_for is not None and remaining_fallback is not None:
                active_model, active_generate = remaining_fallback
                remaining_fallback = primary_failure = None
            try:
                with meter_gemini_attempt(operation, active_model, attempt_index, trace_id=trace_id) as observation:
                    response = active_generate(options)
                    if observation is not None:
                        observation.observe_response(response)
                    return response
            except Exception as error:
                status = gemini_error_status_code(error)
                if fallback_for is not None and status == 404:
                    # Meter the actual failed request, then preserve the
                    # primary 5xx for the existing retry classifier.
                    raise fallback_for from None
                if remaining_fallback is not None and status in {500, 502, 503, 504}:
                    primary_failure = error
                raise
        finally:
            semaphore.release()

    def bounded_sleep(delay):
        if delay >= remaining_budget():
            raise GeminiOperationTimeout("gemini_retry_wait_exceeds_budget")
        sleep(delay)

    try:
        return call_gemini_with_retry(
            operation, limited_call,
            attempts=attempts,
            base_seconds=base_seconds,
            max_seconds=max_seconds,
            jitter_seconds=jitter_seconds,
            sleep=bounded_sleep,
            uniform=uniform,
        )
    except GeminiOperationTimeout as error:
        print(f"[GEMINI BUDGET EXHAUSTED] operation={operation} reason={error}")
        raise
