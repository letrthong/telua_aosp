Code Review & Gerrit Audit Hub
==============================

Welcome to the project **Code Review & Gerrit Audit** documentation workspace!

This workspace was initialized using the Telua **Review** template — designed for **5-Layer Deep Code Reviews**
(Full File Context, Cross-File Impact, Spec/Skill Baseline, Git Regression Check, and Test Verification)
with Mermaid diagrams (``.. mermaid::``) and direct Gerrit CL verification links.

.. note::
   When **Telua AI Agent** generates a new Gerrit review report from **Tasks → 🔍 Review Tasks**,
   it saves the report into ``review/cl_<number>.rst`` and registers it automatically in ``review/index.rst``.

.. toctree::
   :maxdepth: 2
   :caption: Review Workspace:
   :numbered:

   specs/index
   guidelines
   review/index
