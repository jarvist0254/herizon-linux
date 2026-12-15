# Selected model provenance and license notices

This release includes the selected semantic encoder, grounded answer model, seven-way route head, and the unmodified Qwen runtime model listed below. The exact model identities are bound by the captured model registry, route-head manifest, and controller registry; their file hashes are reproduced here so recipients can identify the distributed artifacts.

## Herizon original contributions

Herizon supplies its original training and route-head contributions in this distribution under the repository MIT License. The complete, verbatim repository license is included as `MIT-LICENSE.txt` (SHA-256 `4f69a33064c50186e046b435bfce49f44a19b29ee6eb5fc3ed900a0b144ceaf6`). This grant covers the Herizon original contribution only. It does not claim ownership of upstream pretrained weights, and this notice does not state or assign ownership among individuals or entities.

## Selected learned assets

| Component | Selected file digest | Upstream basis and attribution |
|---|---|---|
| Semantic encoder used by the selected classifier outputs and route head | `opt/herizon/models/semantic/model.safetensors` SHA-256 `1c44a315c664af65bd6070a0413186f81b84f9fec01f85e04c375850541143eb` | `sentence-transformers/all-MiniLM-L6-v2`, revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`, [Apache-2.0](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41). |
| Grounded answer model | `opt/herizon/models/grounded/model.safetensors` SHA-256 `99392027c22512772c28c45e2e48d26e2037b1a34b6efdbe68518d60d4c82c83` | Fine-tuned from `HuggingFaceTB/SmolLM2-135M-Instruct`, revision `12fd25f77366fa6b3b4b768ec3050bf629380bac`, [Apache-2.0](https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct/tree/12fd25f77366fa6b3b4b768ec3050bf629380bac). |
| Herizon seven-way route head | `opt/herizon/controller/route-head/route_head.safetensors` SHA-256 `a29b4018e490b75df2458aa5c6abd779b8686a563876084d8160de5740e75feb` | Herizon original linear-classifier contribution under the repository MIT License; uses the semantic encoder above, whose upstream Apache-2.0 terms and attribution continue to apply. |

The captured `opt/herizon/models/registry.json` SHA-256 is `d487ab81e4e01d3dc5c385ebefa291cdb0a9af9dd12bba37b6e7efc5c020cee5`; the route-head manifest SHA-256 is `9aee3202f581ec7687cb72979c200c0998d659eac11629334c0a3de582444753`. The registry lists the semantic `RESULT.json` receipt at SHA-256 `fe20996541b9f6134ef46bee358e1b751d13cfc56325f6cbcbba36d80573e73c` and labels qualification as development-only on a narrow synthetic OS benchmark, with `missing_target` recall 50%. The route-head manifest records training-data digest `a4619b2e859cee0b0f5ddc15fe7a0848a4a8b5d0bd57d2740c5deb4130244e73` and says threshold selection used a synthetic phrase-family validation split. These are captured provenance references, not claims of independent production qualification; route scores are uncalibrated.

These statements identify the currently selected captured assets. They do not substitute a historical SQuAD plan or report for the present registry, result-receipt, and route-manifest digests above, and they make no broader claim about training data beyond those captured metadata fields.

## Selected runtime controller model

The controller selects the unmodified `Qwen3-0.6B-Q8_0.gguf` from `Qwen/Qwen3-0.6B-GGUF`, revision `23749fefcc72300e3a2ad315e1317431b06b590a`. Its size is 639,446,688 bytes and SHA-256 is `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031`. The captured controller registry SHA-256 is `61a71e4147dbeef2bdfb601879e39cfb5678ca4f43fb0fafae99797a1e4a0986`. The upstream repository identifies this model as [Apache-2.0](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/tree/23749fefcc72300e3a2ad315e1317431b06b590a); the exact complete license text is included as `APACHE-2.0.txt` (SHA-256 `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`).

The selected semantic encoder and grounded model are Apache-2.0 upstream-derived artifacts. The repository MIT notice for Herizon contributions does not replace, relicense, or remove attribution for those upstream-derived artifacts. `APACHE-2.0.txt` supplies the full Apache license text for the selected upstream model assets.
