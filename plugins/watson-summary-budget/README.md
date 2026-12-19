# Watson summary budget for DSH 0.3.0-rc.4

Install this local Host bundle through the plugin manager on the Desktop build named above. It is independent of the historical 0.2.2-rc.5 preset bundles. Do not exempt those bundles from version checking. Remove this bundle in the manager to restore stock dispatch; it writes no settings or session state. If using a local link, keep its checkout in place.

During a model switch the built-in summarizer can address the **previous** model with a 65,536-token output request. On Watson the four long/vision Inkling routes have 10,000-token output ceilings. This adapter forwards just their stock `compaction` calls with an 8,192-token request, including calls from agents that already hold the original preset. It does not reroute the summary, change the normal chat budget, alter a model default, retry, or change the device limits. A truncated summary is still an error, never a successful checkpoint.

The saved RC4 summarization envelope reports its original requested cap; the effective outgoing request is smaller. This compatibility adapter does not move the preset's pressure threshold. A native per-model policy can set both `headroomTokens` and `maxTokens` to 8192 for new sessions. Explicit policies using smaller budgets pass through unchanged. No tools, prompts, headers, session identifiers or responses are recorded by this plugin.
