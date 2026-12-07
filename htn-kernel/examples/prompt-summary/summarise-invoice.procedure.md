---
htn_type: procedure
version: "1.0"
execution_mode: cloud_canvas
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 8.00
settlement: escrow
---
# Summarise a vendor invoice

One model call, with the prompt in the document rather than in a service. The step declares the
field it reads (`invoice_text`), so the same taint rules apply as to any other step: a `PRIVATE`
invoice would be refused here unless a sanitizer declassified it first.

The URL is the endpoint, not the provider: anything that speaks the OpenAI chat shape answers this
step, and `choices[0].message.content` arrives as `$.text`.

## Inputs

- `invoice_text`: text

## Steps

1. [Summarise the invoice][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 8
   - model_name: gpt-4o-mini
   - system: |
       You are a bookkeeper. Answer only from the text you are given, and write "not stated" when
       the text does not contain the answer.
   - prompt: |
       Summarise this invoice in two lines: the vendor, the amount, and the due date.

       {{invoice_text}}
   - inputs: { invoice_text: $.invoice_text, temperature: 0 }
   - outputs: { summary: $.text }
