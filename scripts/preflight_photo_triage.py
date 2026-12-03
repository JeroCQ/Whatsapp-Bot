"""Run once in the existing Tanaka service with `python -m scripts.preflight_photo_triage`.

This probe sends only the bundled synthetic PNG to the configured Gemini model.
It writes a diagnostic event with no conversation or customer association.
"""

import base64
import json

_SOURCE = "photo_triage_preflight"
_EVENT_ID = "synthetic-receipt-20261203-v2"
_SYNTHETIC_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAYAAAADYAQAAAADKFgk8AAAFQElEQVR42u2azYscRRvAf9XT7vTC6vaK4AjGbXLa"
    "k4wSIXmD2cr+A2quHjLHgCcvorDZqV0XWby8+x+kDYgXwT14EMFYoyPsQXCUgOJHdmYVHUQz3XFIZma7uzx0T3Ze"
    "yXSyL4ii3TBD1dC/ej6q+6l6nhphONplUQB/AsAR58H8HyotmyNcUTFxBVAA/0DAuKH0dq3Qa8TOML7YsYWyYmso"
    "Gmp7t/VRWBadZfFDN6zXZQYcXL1Vg9OlnWvqZ+Cx1WX1tErKl+Y18E1pUC/X6rDn35YwcrvVQFuq8oZ2RmgAoQFq"
    "fsRlBVRJaKlEjW2YcfE8QAJKAdAGYOCMVbehSjsD+jO6kkbNGnZ2a4rJhI7KIqpfFZNeGijowihEHnrkkmtzAaCF"
    "BURy0q0yufgsuI4OoJHqEMpVw6nY3Rj6GyiwggnA5ZPSDlwP8WAZiGBeuxYnXw3WyrU1AcSTEg44A+D01OBQpWSA"
    "msnaGg7GRs9FQRfA0z5u2wXAB1hPhFGk7lO1tj0YSxhIHAUC0ESHEiJo6KzdRgdjL830Ky2AwXk5QjoARgK0bdQ1"
    "BQQgqz5uBpSWZv0E4Lh6yAuAhvpYWYBl4E1Yh3VYkE4EYI62ApninS6AAiiAfy+Qxez+PQEdFWRLRsYpSHQOMK/+"
    "8KPKUdUCCL9yt5ut5/c/D682d+a3dl/k/h/Pe647FUjeutAdcenXZO3tm72vfunfqn+9demzLy9MA8J1Vd9qVC13"
    "Qajmort1xTELQeJU1FQbNsU2wIPYbBqXmVnjasTZ7akqzZoA4BqzrIkB9MQA+G8wFSilOxKXkhrRZeTQlbA0VSUC"
    "wpeXWyQErAiHFSPK29YtpkoIz77iVWZo2wg1J6p8aonHB50nHvHunPoVq2gBFEAu0L43IAuOwd0ldLvjQTNmaTf2"
    "thr3olKabJhP+/E7Nx5TU4GovXV5xx3GsvnB6Se/wJXOR1ZlU0yX4Lj9g2e6pl67ac4/H5sum0QPizyjzcZxYw9W"
    "ZTNaObdQtxs7OYUnC0hSi4dyc5ga8R7A/nQb7LRZbq+VU/QhgMWcXDRr+6M0kzEQ9UyODVZjDRE5m96K7dFbj+TL"
    "Z2b2V3Nneo6wItb1nND8NqyId+dKz70+taw2GVs/NGbPpJ8jxVbvnp9WddTHW+ePXgSBAvgbAPHRgI4yWdAersqT"
    "1/HtocoF5vX4RTtI49JLPS9fpYtPhb80L9/47j+2twe0So7MB8wLyerNgzj28aQCrMDNB1Zl6DSPBxszAsAM7mZ0"
    "eEp22ES8KsuyNy7k5Bpdbi+qNTjQ+N7dFi0LQPtGjTAbDBhAEpkgyAc2PVet4Kr3I/2AHQgnquh8QOgSc/wm1H0+"
    "4rzD67M5ZhT71gIogAIogAL4y4DQs/r99VPuDTqj3c/EE2VxIlS70Bnttrr9H/rmRa9xzJoASjunYbFxFa4rxE8f"
    "D3/Sez5wfbxFKe3Ofz+YVKliKcDt87nOynct1SLt9bvAHIzuYIMBxqdd1QjAYY4ESA4rgJOAQ6CTLH+qeqQ9x50Y"
    "5jaQKKC/z4lxigZbcAIbp91M+91JoPsJdOqeq44pA7ELcAaOKUOS5nOhbE0A8bOnYXH9230e1RaUAoCtWD6qLXCb"
    "APPan3Rrmh+6e5Rup0FmtaRLoGx95U4znX57WpIlubV2HSQCg1Qwys6q/uAlRe120n4F0l6Wkibqf4HX+tBH9WSm"
    "UtW3oCdRlhJA//AMLQNKS53lJdk+p4DYgYWzKM4pAPWBE58MPavY/hRAARQAOcW2qbcfWYIo/s/3twB+B2G1HVPR"
    "G3olAAAAAElFTkSuQmCC"
)


def main():
    from config import config
    if config.BUSINESS_ID != "tanaka":
        return 2
    from bot import SYSTEM_INSTRUCTION, client
    from database import supabase
    from payment_reviews import parallel_payment_review_enabled
    from photo_triage import (
        MODEL, configured_product_names, finish_photo_event, photo_failure, request_photo_triage,
    )
    from provider_errors import sanitize_text

    try:
        claim = supabase.table("processed_webhook_events").upsert({
            "source": _SOURCE, "event_id": _EVENT_ID, "status": "received",
        }, on_conflict="source,event_id", ignore_duplicates=True).execute()
    except Exception as error:
        print(json.dumps({"claim_error": type(error).__name__}))
        return 2
    if not claim.data:
        print(json.dumps({"status": "already_claimed", "event_id": _EVENT_ID}))
        return 2

    photo = base64.b64decode(_SYNTHETIC_PNG, validate=True)
    names = configured_product_names(SYSTEM_INSTRUCTION)

    def probe():
        try:
            outcome = request_photo_triage(client, photo, "image/png", "", names,
                                           operation=_SOURCE)
        except Exception as error:
            return {"ok": False, **photo_failure(error, "inference"),
                    "detail": sanitize_text(getattr(error, "message", ""),
                                            (getattr(config, "GEMINI_API_KEY", ""),))}
        return {"ok": outcome["kind"] == "possible_receipt", "kind": outcome["kind"]}

    review_enabled = parallel_payment_review_enabled(config)
    result = {"model": MODEL, "expected": "possible_receipt", "review_enabled": review_enabled,
              "minimal_schema": probe() if review_enabled else {"ok": False, "stage": "configuration"}}
    passed = result["minimal_schema"]["ok"]
    recorded = finish_photo_event(supabase, _SOURCE, _EVENT_ID,
                                  status="processed" if passed else "failed", result=result)
    print(json.dumps({"recorded": recorded, **result}, sort_keys=True))
    return 0 if recorded and passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
