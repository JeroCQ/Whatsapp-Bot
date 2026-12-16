# Chatty in action: a catalog question and a human handoff

> **Illustrative walkthrough.** The shop, products, prices, and messages below are fictional. This is not a production transcript, a recorded live run, or a checkout demo.

## 1. Answer a routine product question

| Who | Message |
| --- | --- |
| Shopper | Hi. Do you have a dairy-free gift box? |
| Chatty | Yes. The Cacao Sampler is marked dairy-free in our sample catalog. It costs COP 45,000. Would you like the catalog? |
| Shopper | Yes, please. |
| Chatty | Here is the catalog. A team member can confirm pickup or delivery details. |

The assistant uses the store's configured product information. The model helps interpret the request and phrase the response; it does not decide prices or inventory.

## 2. Hand off a request that needs a person

| Who | Message |
| --- | --- |
| Shopper | Could you deliver 20 boxes by 8 a.m. tomorrow and invoice my company? |
| Chatty | I'll pass that to the team so they can confirm availability, delivery, and invoicing. |
| Operator inbox | The team receives the conversation and the request context. No delivery or order is confirmed automatically. |

## Inspect the implementation

- [Product catalog selection tests](../tests/test_business_catalog_selection.py): check that selection uses the deployment's configured catalog.
- [Chatwoot integration tests](../tests/test_chatwoot_integration.py): cover operator handoff and behavior when catalog delivery fails.
- [Backend entry point](../main.py): connects incoming events, background processing, and the responses sent back to the channel.

[Back to the project overview](../README.md)
