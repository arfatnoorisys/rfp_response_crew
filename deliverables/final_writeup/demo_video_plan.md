# Demo Video Recording Plan (Maximum 5 Minutes)

1. **0:00 – 0:45 | Setup & Tender Upload**:
   - Sign in via OIDC; show Knowledge Library dashboard and RBAC separation.
   - Upload a tender PDF (e.g., Hospital Management System) and start a new run.
2. **0:45 – 1:45 | Requirements Analyst & Checkpoint 1**:
   - Inspect extracted Must/Should requirements, page references, and flagged suspicious instructions.
   - Edit a requirement note and approve **Checkpoint 1** (showing version bump and audit trail).
3. **1:45 – 2:30 | Parallel Researcher & Estimator + No-Invented-Experience Trap**:
   - Show **Researcher** and **Estimator** running in parallel.
   - Highlight that for the Hospital tender (with no hospital case studies), Researcher explicitly reports missing evidence and invents zero hospital experience.
4. **2:30 – 3:30 | Crash-and-Resume Demonstration**:
   - Interrupt/restart the Streamlit server mid-run or before Writer/Reviewer completes.
   - Reopen **Run history** → **Tender Analysis Workspace** → resume from the exact persisted `PostgresSaver` checkpoint without repeating completed paid AI calls.
5. **3:30 – 4:30 | Compliance Review, Checkpoint 2 & DOCX Export**:
   - Inspect the 9-section proposal draft and Compliance Reviewer status.
   - Demonstrate that DOCX export is blocked before Checkpoint 2 approval, then approve **Checkpoint 2** and download the generated `.docx` from S3.
6. **4:30 – 5:00 | Cost & Langfuse Observability**:
   - Show total AI cost (< USD 3.00) and Langfuse trace containing only safe operational metadata (zero tender/proposal text).
