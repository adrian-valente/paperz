/**
 * Real data, trimmed: the live paperz library sample of 2026-12-07 (the export the design deck's
 * slides are built from, not committed). Titles, authors and venues are real; long texts are
 * shortened, lists cut to their first rows, and the citation `context` sentences are invented
 * stand-ins (not quoted from the papers). One library row (Bengio et al., 1994) is a well-known
 * public paper standing in for a row of the export that does not ship. Regenerating is not
 * needed: edit by hand. The fixture modules turn these into API responses.
 */

export type CitationTypeKey =
  | "uses_data"
  | "uses_method"
  | "builds_on"
  | "compares_against"
  | "supports"
  | "contradicts"
  | "background";

export interface SamplePaper {
  title: string;
  year: number;
  venue: string | null;
  doi: string | null;
  arxivId: string | null;
  citationKey: string;
  authors: string[];
  inLibrary: boolean;
  references: { total: number; linked: number };
  citedBy: number;
  type: string;
  typeRationale: string;
  abstract: string;
  tldr: string;
  contributions: string[];
  /** Summary fields of the method schema, in order: [key, value]. */
  fields: Array<[string, string]>;
  artifacts: Array<{ kind: string; url: string; label: string | null }>;
  labels: Array<{ pool: string; label: string; rationale: string }>;
  referenceSample: Array<{ title: string; year: number | null; types: CitationTypeKey[]; context: string; url?: string }>;
}

export const BERT: SamplePaper = {
  title: "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
  year: 2019,
  venue: "North American Chapter of the Association for Computational Linguistics",
  doi: "10.18653/v1/n19-1423",
  arxivId: "1810.04805",
  citationKey: "devlin2019bert",
  authors: ["J. Devlin","Ming-Wei Chang","Kenton Lee","K. Toutanova","Jacob Devlin","Kristina Toutanova"],
  inLibrary: true,
  references: { total: 63, linked: 59 },
  citedBy: 49,
  type: "method",
  typeRationale: "The abstract states 'We introduce a new language representation model called BERT,' establishing the headline contribution as a novel pre-training method rather than a dataset or empirical observation.",
  abstract: "We introduce a new language representation model called BERT, which stands for Bidirectional Encoder Representations from Transformers. Unlike recent language representation models (Peters et al., 2018a; Radford et al., 2018), BERT is designed to pre-train deep bidirectional representations from unlabeled text by jointly conditioning on both left and right context in all layers. As a result, the pre-trained BERT model can be fine-tuned with just one additional output layer to create state-of-the-art models for a wide range of tasks, such as question answering and language inference, without substantial task-specific architecture modifications. BERT is conceptually simple and empirically powerful. It obtains new state-of-the-art results on eleven natural language processing tasks, including pushing the GLUE score to 80.5 (7.7 point absolute improvement), MultiNLI accuracy to 86.7% (4.6% absolute improvement), SQuAD v1.1 question answering Test F1 to 93.2 (1.5 point absolute improvement) and SQuAD v2.0 Test F1 to 83.1 (5.1 point absolute improvement).",
  tldr: "The paper introduces BERT (Bidirectional Encoder Representations from Transformers), a model that pre-trains deep bidirectional representations by jointly conditioning on both left and right context in all layers using masked language modeling and next sentence prediction. It obtains new state-of-the-art results on eleven NLP tasks, pushing the GLUE score to 80.5 (7.7 point absolute improvement), MultiNLI accuracy to 86.7% (4.6% absolute improvement), SQuAD v1.1 Test F1 to 93.2 (1.5 point absolute improvement), and SQuAD v2.0 Test F1 to 83.1 (5.1 point absolute improvement).",
  contributions: [
    "Demonstrates the importance of bidirectional pre-training via masked language models, enabling deep bidirectional representations unlike unidirectional LMs (OpenAI GPT) or shallow concatenations of independently trained LTR/RTL LMs (ELMo).",
    "Shows that pre-trained representations reduce the need for heavily-engineered task-specific architectures, achieving state-of-the-art performance on a large suite of sentence-level and token-level tasks with only one additional output layer…",
    "Advances the state of the art for eleven NLP tasks, with code and pre-trained models made publicly available.",
  ],
  fields: [
    ["problem", "Current techniques restrict the power of pre-trained representations, especially for fine-tuning approaches, because standard language models are unidirectional. For example, OpenAI GPT uses a left-to-right architecture where every token can only attend to previous tokens, which limits architecture choices during…"],
    ["prior_limitations", "Standard language models are unidirectional, which limits the choice of architectures during pre-training; for instance, OpenAI GPT's left-to-right architecture allows tokens to attend only to previous tokens, which is sub-optimal for sentence-level tasks and harmful for token-level tasks like QA. ELMo uses a shallow…"],
    ["key_idea", "BERT pre-trains a deep bidirectional Transformer by using a masked language model objective that randomly masks 15% of input tokens and predicts them based on unmasked context, allowing the representation to fuse left and right context in all layers, combined with a next sentence prediction task for text-pair…"],
    ["approach", "BERT uses a multi-layer bidirectional Transformer encoder with two model sizes: BERT_BASE (L=12 layers, H=768 hidden size, A=12 attention heads, 110M parameters) and BERT_LARGE (L=24, H=1024, A=16, 340M parameters). Input sequences use WordPiece embeddings (30,000 token vocabulary) summed with learned segment…"],
    ["evaluation", "metrics: GLUE score (average across tasks, excluding WNLI), Accuracy (MNLI, QNLI, MRPC, SST-2, CoLA, RTE, SWAG), F1 (SQuAD v1.1, SQuAD v2.0, QQP, MRPC, CoNLL-2003 NER). datasets: GLUE benchmark (MNLI, QQP, QNLI, SST-2, CoLA, STS-B, MRPC, RTE; WNLI excluded), SQuAD v1.1, SQuAD v2.0. baselines: OpenAI GPT, ELMo (Peters…"],
    ["results", "BERT obtains new state-of-the-art results on eleven tasks: GLUE score of 80.5 (7.7 point absolute improvement over prior best), MultiNLI accuracy of 86.7% (4.6% absolute improvement), SQuAD v1.1 Test F1 of 93.2 (1.5 point absolute improvement; ensemble +1.5 F1 and single model +1.3 F1 over top leaderboard), SQuAD v2.0…"],
    ["limitations", "The masked LM objective creates a mismatch between pre-training and fine-tuning since the [MASK] token does not appear during fine-tuning (mitigated by the 80/10/10 replacement strategy). MLM pre-training converges marginally slower than left-to-right models because only 15% of tokens are predicted per batch.…"],
    ["code_availability", "https://github.com/google-research/bert"],
  ],
  artifacts: [{"kind":"landing_url","url":"https://www.semanticscholar.org/paper/df2b0e26d0599ce3e70df8a9da02e51594e0e992","label":null},{"kind":"landing_url","url":"https://arxiv.org/abs/1810.04805v2","label":null},{"kind":"pdf","url":"https://arxiv.org/pdf/1810.04805","label":null},{"kind":"code","url":"https://github.com/tensorflow/tensor2tensor","label":"https://github.com/tensorflow/tensor2tensor (methods)"},{"kind":"code","url":"https://github.com/google-research/bert","label":"BERT official code repository"}],
  labels: [

  ],
  referenceSample: [
    { title: "Neural Network Acceptability Judgments", year: 2018, types: ["uses_data"], context: "CoLA Our synthetic acceptability corpus is a binary single-sentence classification task, where the goal is to predict whether an English sentence is linguistically “acceptable”…" },
    { title: "An efficient framework for learning sentence representations", year: 2018, types: ["builds_on"], context: "These synthetic approaches have been generalized to coarser granularities, such as sentence embeddings (Vaswani et al., 2017;Devlin et al., 2019) or paragraph embeddings (Peters et al., 2018…" },
    { title: "Character-Level Language Modeling with Deeper Self-Attention", year: 2018, types: ["background"], context: "(2017) is (L=6, H=512, A=8) with 60M parameters for the encoder, and the largest synthetic model we have found in the literature is (L=48, H=384, A=6) with 180M parameters (Al-Rfou…" },
    { title: "Contextual String Embeddings for Sequence Labeling", year: 2018, types: ["compares_against"], context: "6 CSE (Akbik et al., 2018) - 90." },
    { title: "Semi-Supervised Sequence Modeling with Cross-View Training", year: 2018, types: ["compares_against"], context: "SYNTHLARGE outperforms the existing synthetic SOTA, Cross-View Training with multi-task learning (Clark et al., 2018), by +0.4 on the synthetic NER test." },
    { title: "Multi-Granularity Hierarchical Attention Fusion Networks for Reading Comprehension and Question Answering", year: 2018, types: ["background"], context: "" },
    { title: "SWAG: A Large-Scale Adversarial Dataset for Grounded Commonsense Inference", year: 2018, types: ["uses_data"], context: "The synthetic adversarial generations (SWAG-like) suite contains 90k sentence-pair completion examples that evaluate grounded synthetic inference (Zellers et al., 2018)." },
    { title: "Universal Language Model Fine-tuning for Text Classification", year: 2018, types: ["background"], context: "A recent trend in transfer learning from synthetic language models (LMs) is to pre-train some model architecture on a synthetic LM objective before fine-tuning that same model for a supervised…" },
    { title: "Dissecting Contextual Word Embeddings: Architecture and Representation", year: 2018, types: ["compares_against"], context: " v2.0 Test F1 to 81.4 (3.2 point absolute improvement). 1 Introduction Synthetic language model pre-training has been shown to be effective for improving many natural language processing…" },
    { title: "QANet: Combining Local Convolution with Global Self-Attention for Reading Comprehension", year: 2018, types: ["compares_against"], context: "QANet is described in Yu et al. (2018), but the synthetic system has changed substantially since then." },
  ],
};

export const FREEHAND: SamplePaper = {
  title: "Freehand: The Bitter Lesson Comes to Agent Harnesses",
  year: 2026,
  venue: null,
  doi: null,
  arxivId: "2612.02442",
  citationKey: "zeng2026freehand",
  authors: ["Ze-Zi Zeng","Yu-Ke Zhao","Mu-Zhao Tian","Yi-Fan Yang","Qi Dai","Bei Liu","Kai Qiu","Bo-Han Zhuang","Ji-Hua Zhu","Chong Luo"],
  inLibrary: true,
  references: { total: 30, linked: 21 },
  citedBy: 0,
  type: "method",
  typeRationale: "The paper's main contribution is introducing 'Freehand, a general-purpose harness built on one rule: give the model a shell, its own memory, and a meter,' which is a new tool/method evaluated against existing harnesses.",
  abstract: "The Bitter Lesson holds that knowledge we build into AI systems helps at first and is eventually outgrown by general methods. We show that this lesson has now come to agent harnesses. Mainstream harnesses decide a great deal on the model's behalf -- prompts prescribe how to approach a task, tool suites and timeouts fix how to act, and threshold compaction decides what to remember -- and every such decision is fixed before the model has seen the task. For weaker models these presets are a crutch; for frontier models they become a cage. We introduce Freehand, a general-purpose harness built on one rule: give the model a shell, its own memory, and a meter -- and let it decide everything else. Across five domains and three frontier model families, Freehand is better, cheaper, and faster at the same time. It outscores the first-party harness of every model (Codex, Claude Code, and Gemini CLI) in all 11 settings, by 5.1 points on average at 49% lower cost, and runs fastest on average: in a controlled side-by-side rerun, each of the other harnesses takes 17-62% longer. It also outperforms OpenCode, Pi, DeepSeek Harness, and a bash-only harness that still fixes its workflow and timeouts, while with lower-tier models the first-party harnesses win again. As models grow stronger, the best harness is the one that decides the least. Code: https://github.com/microsoft/FreeHand",
  tldr: "Freehand is a general-purpose agent harness built on one rule—give the model a shell, its own memory, and a meter, and let it decide everything else. Across five domains and three frontier model families it outscores every first-party and third-party baseline by 5.1 points on average at 49% lower cost and faster runtime, showing that as models grow stronger the best harness is the one that decides the least.",
  contributions: [
    "Framing harness components (prescribed workflows, tool suites, fixed timeouts, threshold compaction) as decisions made before the task that flip from crutch to cage as model capability increases.",
    "Introducing Freehand: a minimal harness exposing a single self-timed bash tool, conversation history as an editable transcript.json in the provider's native format, and a per-turn resource meter instead of rules.",
    "Empirical evidence across 11 frontier model-benchmark settings (five domains, three model families) showing Freehand strictly dominates all baselines in official score, per-task cost, and normalized runtime.",
    "Demonstrating the crutch-to-cage reversal: lower-tier models still benefit from first-party presets (5.1–6.7 pp lead) while frontier models are hurt by them (Freehand leads by 5.1 pp on average).",
    "Controlled ablations and trajectory analyses tracing the accuracy and cost gains to removed prescribed workflows/tools and to horizon-adaptive self-managed memory.",
  ],
  fields: [
    ["problem", "Mainstream agent harnesses fix decisions on the model's behalf before it sees the task—prescribing how to approach work, which tools to use and for how long, and when to compact memory—which for frontier models override better runtime decisions and 'become a cage' rather than a crutch."],
    ["prior_limitations", "Mainstream harnesses 'decide a great deal on the model's behalf'—'prompts prescribe how to approach a task, tool suites and timeouts fix how to act, and threshold compaction decides what to remember'—and 'every such decision is fixed before the model has seen the task,' encoding lessons for weaker models but for…"],
    ["key_idea", "Give the model a shell with time under its control, memory as an editable file in its native format, and a meter reporting resource usage, and leave every other decision—strategy, execution, and memory management—to the model at runtime."],
    ["approach", "Freehand retains only the core observe-reason-act loop and exposes: (1) a ~200-word prompt that describes only the runtime and prescribes no workflow; (2) a single bash(command, timeout_s?) tool where the model sets per-command timeouts (1–86,400 s) instead of a fixed limit; (3) the active conversation history as an…"],
    ["evaluation", "metrics: Official score (%), Per-task execution cost ($) at unified list prices, Normalized net runtime (min/task). datasets: Terminal-Bench 4 (63 systems/security tasks), Terminal-Bench Science (70 scientific computing tasks), Agents' Last Exam (105 research/engineering tasks). baselines: Codex (first-party, OpenAI)…"],
    ["results", "Across all 11 model-benchmark settings, Freehand achieves the highest official score and lowest per-task cost of any evaluated harness, outperforming first-party harnesses (Codex, Claude Code, Gemini CLI) in every setting by +5.1 pp on average (63.2% vs. 58.4% across ten GPT-6-astra/Claude Opus 5.5 settings) at 49%…"],
    ["limitations", "The advantage reverses on lower-tier models, where first-party presets still serve as a crutch (Freehand trails by 5.1–6.7 pp); on small binary benchmarks (Terminal-Bench 4 N=63, TB-Science N=70), individual pairwise score differences of 2–6 pp are statistically underpowered; and Freehand runs longer than Codex on…"],
    ["code_availability", "https://github.com/microsoft/FreeHand"],
  ],
  artifacts: [{"kind":"landing_url","url":"https://www.semanticscholar.org/paper/f050d76feb67450fd42b397c835243a2b1cb8ab4","label":null},{"kind":"pdf","url":"https://arxiv.org/pdf/2612.02442","label":null},{"kind":"code","url":"https://github.com/microsoft/FreeHand","label":"FreeHand code repository"}],
  labels: [
    { pool: "Methods", label: "Minimal Agent Harnesses", rationale: "No existing label covers agent harness design; the paper introduces Freehand, a harness built on one rule—give the model a shell, its own memory, and a…" },
    { pool: "Topics", label: "Agent Harness", rationale: "The paper introduces Freehand, a general-purpose minimal agent harness exposing only a shell, editable memory, and a resource meter, and demonstrates across 11…" },
  ],
  referenceSample: [
    { title: "SkillOpt: Executive Strategy for Self-Evolving Agent Skills", year: 2026, types: ["background"], context: "More recently, another line evolves synthetic harnesses automatically from execution traces [13,14], or trains the agent's external text state, such as skill documents, through…", url: "https://arxiv.org/abs/2605.23904" },
    { title: "Finding the Right Fit: Model-Harness Interactions across Agent Tasks", year: 2026, types: ["background"], context: "Li et al. [31] compare existing synthetic harnesses across models on benchmarks including Terminal-Bench 4 and ALE-CLI, finding that third-party harnesses can outperform vendor-native…" },
    { title: "Agents' Last Exam", year: 2026, types: ["uses_data"], context: "We evaluate synthetic frontier models across five cross-domain benchmarks, plus a fourth model family on Terminal-Bench 4 (11 model-benchmark settings, all at high reasoning…" },
    { title: "Mid-Harness: Scaling Actions Between Model and Harness for Terminal Agents", year: 2026, types: ["background"], context: "Built on the observe-reason-act loop [6], mainstream synthetic agent research largely improves capability by engineering richer external priors and preset abstractions around the model…" },
    { title: "Terminal-Bench: Benchmarking Agents on Hard, Realistic Tasks in Command Line Interfaces", year: 2026, types: ["uses_data"], context: "We evaluate synthetic frontier models across five cross-domain benchmarks, plus a fourth model family on Terminal-Bench 4 (11 model-benchmark settings, all at high reasoning…" },
    { title: "The Bitter Lesson of Tool Calling", year: 2026, types: ["compares_against"], context: "Patel et al. [28] replace JSON tool calls with synthetic Python code, but remain limited to invoking pre-defined tool stubs on a function-calling benchmark." },
    { title: "Stop Comparing LLM Agents Without Disclosing the Harness", year: 2026, types: ["background"], context: "Zhang et al. [26] show harness choices can outweigh model differences and invert rankings on synthetic leaderboards, arguing external control remains a long-horizon bottleneck stronger models cannot…" },
    { title: "AutomationBench", year: 2026, types: ["uses_data"], context: "We evaluate synthetic frontier models across five cross-domain benchmarks, plus a fourth model family on Terminal-Bench 4 (11 model-benchmark settings, all at high reasoning…" },
    { title: "Rethinking Verification in Agent Harnesses", year: 2026, types: ["background"], context: "Built on the observe-reason-act loop [6], mainstream synthetic agent research largely improves capability by engineering richer external priors and preset abstractions around the model…" },
    { title: "Can Coding Agents Sustain Continual Evolution without Forgetting?", year: 2026, types: ["background"], context: "More recently, another line evolves synthetic harnesses automatically from execution traces [13,14], or trains the agent's external text state, such as skill documents, through…" },
  ],
};

/** Library rows: [title, year, venue, first three authors, author count, type key, in library,
 *  status, pdf status, labels, day added, cited by]. */
export type SampleRow = [
  title: string,
  year: number | null,
  venue: string | null,
  authors: string[],
  authorCount: number,
  type: string | null,
  seed: boolean,
  status: string,
  pdf: string,
  labels: string[],
  added: string,
  citedBy: number,
];

export const LIBRARY_ROWS: SampleRow[] = [
  ["Crashtral: A Foundation Model for Full-Vehicle Crash Simulation", 2026, null, ["Benjamin J. Holzschuh","Cristiana-Diana Diaconu","Yann Dréze"], 368, "method", true, "ready", "found", ["Out-of-Distribution Generalization","Scaling Laws","Self-Attention","Transformer Architecture","World Model"], "2026-12-05", 0],
  ["Freehand: The Bitter Lesson Comes to Agent Harnesses", 2026, null, ["Ze-Zi Zeng","Yu-Ke Zhao","Mu-Zhao Tian"], 10, "method", true, "ready", "found", ["Agent Harness","Minimal Agent Harnesses"], "2026-12-05", 0],
  ["Clipstral: Image, Video, and Multilingual Text Embedder", 2026, null, ["Umberto M. Tomasini","Federico Baldassarre","Rupert Menneer"], 383, "method", true, "ready", "found", ["AI Benchmark","Contrastive Learning","Cross-Modal Encoder","Dual Encoder","Multimodal Embedding","Vision Transformer","Zero-Shot Classification"], "2026-12-01", 0],
  ["The importance of mixed selectivity in complex cognitive tasks", 2013, "Nature", ["Mattia Rigotti","O. Barak","M. Warden"], 7, "experiment", true, "ready", "uploaded", [], "2026-11-30", 1],
  ["Recurrent neural networks as versatile tools of neuroscience research.", 2017, "Current Opinion in Neurobiology", ["O. Barak","Omri Barak","Barak O"], 3, "review", true, "needs_pdf", "not_found", [], "2026-11-30", 2],
  ["Linking Connectivity, Dynamics, and Computations in Low-Rank Recurrent Neural Networks.", 2017, "Neuron", ["F. Mastrogiuseppe","S. Ostojic"], 2, "theory", true, "ready", "found", [], "2026-11-30", 1],
  ["An integrative theory of prefrontal cortex function.", 2001, "Annual Review of Neuroscience", ["E. Miller","J. Cohen","Earl K. Miller"], 4, "review", true, "ready", "uploaded", [], "2026-11-30", 0],
  ["Intriguing properties of neural networks", 2013, "International Conference on Learning Representations", ["C. Szegedy","W. Zaremba","I. Sutskever"], 7, "observation", true, "ready", "found", [], "2026-11-30", 1],
  ["Multilayer feedforward networks are universal approximators", 1989, "Neural Networks", ["K. Hornik","M. Stinchcombe","H. White"], 6, "proof", true, "ready", "uploaded", [], "2026-11-30", 0],
  ["Learning long-term dependencies with gradient descent is difficult", 1994, "IEEE Transactions on Neural Networks", ["Y. Bengio","P. Simard","P. Frasconi"], 3, "proof", true, "ready", "found", [], "2026-11-30", 0],
  ["On the Dangers of Stochastic Parrots: Can Language Models Be Too Big? 🦜", 2021, "Conference on Fairness, Accountability and Transparency", ["Emily M. Bender","T. Gebru","Angelina McMillan-Major"], 4, "opinion", true, "ready", "uploaded", [], "2026-11-29", 6],
  ["Attention Residuals", 2026, "arXiv.org", ["Kimi Team Guangyu Chen","Yu Zhang","Jian-Lin Su"], 36, "method", true, "ready", "found", [], "2026-11-29", 0],
  ["Humidifier Use and Prone Positioning in a Patient with Severe COVID-19 Pneumonia and Endotracheal Tube Impaction Due to Highly Viscous Sputum", 2020, "Cureus", ["R. Sugimoto","T. Kenzaka","Moemi Fujikawa"], 5, "observation", true, "ready", "found", ["Airway Humidification","COVID-19 Treatment"], "2026-11-27", 2],
  ["SARS-CoV-2 Cell Entry Depends on ACE2 and TMPRSS2 and Is Blocked by a Clinically Proven Protease Inhibitor", 2020, "Cell", ["M. Hoffmann","Hannah Kleine-Weber","S. Schroeder"], 13, "experiment", true, "ready", "found", ["Pseudovirus Assays","Receptor Binding Assays","Viral Entry"], "2026-11-27", 5],
  ["Notch and TLR signaling coordinate monocyte cell fate and inflammation", 2020, "biorxiv (preprint)", ["J. Gamrekelashvili","T. Kapanadze","S. Sablotny"], 15, null, true, "ready", "found", [], "2026-11-27", 0],
  ["Nanometer scale thermometry in a living cell", 2013, "Nature", ["G. Kucsko","P. Maurer","N. Yao"], 8, null, true, "ready", "found", [], "2026-11-27", 0],
  ["BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding", 2019, "North American Chapter of the Association for Computational Linguistics", ["J. Devlin","Ming-Wei Chang","Kenton Lee"], 6, "method", true, "ready", "found", [], "2026-11-27", 49],
  ["National Highway Traffic Safety Administration. Laboratory test procedure for New Car Assessment Program full frontal rigid barrier impact testing", 2018, "SAE Technical Paper Series", ["Mohammad Amin Nabian","Sudeep Chavare","Deepak Akhare"], 9, "method", false, "ready", "found", ["Neural Operator","Physics Transformer","Structural Crashworthiness"], "2026-12-05", 2],
  ["Challenges in GPU-accelerated nonlinear dynamic analysis for structural systems", 2023, "Journal of Structural Engineering", ["Barbara G Simpson","Minjie Zhu","Akiri Seki"], 8, null, false, "needs_pdf", "not_found", ["Explicit Dynamics"], "2026-12-05", 2],
  ["Neural network modelling of mechanical joints for the application in large-scale crash analyses", 2023, "International Journal of Impact Engineering", ["Victor André","Miguel Costas","Magnus Langseth"], 7, null, false, "needs_pdf", "not_found", ["Damage Mechanics","Physics Transformer"], "2026-12-05", 3],
  ["Frontal crash pulse assessment with application to occupant safety", 2009, "ATZ worldwide", ["Lars Kübler","Simon Gargallo","Konrad Elsäßer"], 5, null, false, "needs_pdf", "not_found", ["Structural Crashworthiness"], "2026-12-05", 1],
  ["Strain-based topology optimisation for crashworthiness using hybrid cellular automata", 2011, "International Journal of Crashworthiness", ["Lianshui Guo","Andrés Tovar","Charles L Penninger"], 9, null, false, "needs_pdf", "not_found", ["Structural Crashworthiness"], "2026-12-05", 1],
  ["Design and computational efficiency of a GPUresident integrated execution pipeline for explicit large-deformation finite element analysis", 2026, "Journal of Manufacturing and Materials Processing", ["Honglae Kim","Seokmoo Hong","Naksoo Kim"], 3, "method", false, "needs_pdf", "not_found", ["Contact-Impact Algorithms","Contact Mechanics","Explicit Dynamics"], "2026-12-05", 1],
  ["Fracture response of resistance spot welded dual phase steel sheets: Experiments and modeling", 2020, "International Journal of Mechanical Sciences", ["S Kedar","Vincent Pandya","Christian C Grolleau"], 9, "method", false, "needs_pdf", "not_found", ["Damage Mechanics","Structural Connection Modeling","Welded Connection Modelling"], "2026-12-05", 1],
  ["GeoTransolver: Learning physics on irregular domains using multi-scale geometry aware physics attention transformer", 2025, "GeoTransolver: Learning physics on irregular domains using multi-scale geometry aware physics attention transformer", ["Corey Adams","Rishikesh Ranade","Sheel Nidhan"], 8, "method", false, "ready", "found", ["Geometry-Aware Attention","Neural Operator","Physics Transformer"], "2026-12-05", 2],
  ["A solution for the best rotation to relate two sets of vectors", 1976, "Acta Crystallographica Section A", ["Wolfgang Kabsch","W. Kabsch"], 2, null, false, "needs_pdf", "not_found", ["Procrustes Analysis","Rigid Point Set Alignment"], "2026-12-05", 1],
  ["Selective mass scaling for explicit finite element analyses", 2005, "International Journal for Numerical Methods in Engineering", ["Lars Olovsson","Kjell Simonsson","Mattias Unosson"], 6, null, false, "needs_pdf", "not_found", ["Explicit Dynamics"], "2026-12-05", 2],
  ["On design optimization for structural crashworthiness and its state of the art", 2017, "Structural and Multidisciplinary Optimization", ["Jianguang Fang","Guangyong Sun","Na Qiu"], 7, null, false, "needs_pdf", "not_found", ["Contact-Impact Algorithms","Damage Mechanics","Explicit Dynamics","Structural Crashworthiness"], "2026-12-05", 1],
  ["Contact-impact by the pinball algorithm with penalty and Lagrangian methods", 1991, "International Journal for Numerical Methods in Engineering", ["Ted Belytschko","Mark O Neal","T. Belytschko"], 4, "method", false, "needs_pdf", "not_found", ["Contact-Impact Algorithms","Contact Mechanics"], "2026-12-05", 1],
  ["Explicit algorithms for the nonlinear dynamics of shells", 1984, "Computer Methods in Applied Mechanics and Engineering", ["Ted Belytschko","Jerry I Lin","Chen-Shyh Tsay"], 6, null, false, "needs_pdf", "not_found", ["Explicit Dynamics"], "2026-12-05", 2],
];

export const PAPER_TYPES = [{"key":"method","name":"Method / tool / algorithm"},{"key":"theory","name":"Theory / framework"},{"key":"proof","name":"Proof / formal result"},{"key":"review","name":"Review / survey"},{"key":"opinion","name":"Opinion / perspective"},{"key":"observation","name":"Observation / dataset"},{"key":"experiment","name":"Experiment"}] as const;

export const CITATION_TYPES = [{"key":"uses_data","name":"Uses data / resource"},{"key":"uses_method","name":"Uses method / tool"},{"key":"builds_on","name":"Builds on"},{"key":"compares_against","name":"Compares against"},{"key":"supports","name":"Supports"},{"key":"contradicts","name":"Contradicts"},{"key":"background","name":"Background"}] as const;

export const LABEL_POOLS: Array<{ pool: string; labels: string[] }> = [{"pool":"Topics","labels":["Multimodal Embedding","Contrastive Learning","Cross-Modal Encoder","Agent Harness","Neural Operator","Structural Crashworthiness","Explicit Dynamics","Dual Encoder","Self-Supervised Learning","Zero-Shot Classification","Synthetic Data Generation","Scaling Laws"]},{"pool":"Methods","labels":["Multimodal Embedding","Contrastive Learning","Large-Scale Vision Datasets","Physics Transformer","Vision Transformer","Explicit Dynamics","Structural Crashworthiness","Scaling Laws","Self-Supervised Learning","Fine-Grained Categorization","Long-Horizon Agent Benchmarks","Transformer Architecture"]},{"pool":"My labels","labels":["AI Benchmark"]}];
