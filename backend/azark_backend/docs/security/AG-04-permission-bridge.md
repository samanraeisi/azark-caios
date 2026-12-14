# AZARK OS — SPRINT AG-04 ENGINEERING REPORT
## Secure Permission Bridge & PolicyGate Integration
**Reference Date:** November 7, 2026  
**Architecture Layer:** Core Security / Hermes Orchestration  
**Status:** COMPLETE  

---

### 1. Architectural Summary & Responsibilities
- **`AgentPermissionBridge` (`core/security/permission_bridge.py`):** لایه هماهنگ‌کننده مستقل بین پروتکل ACP و گیت‌های امنیتی AZARK. مسئول نرمال‌سازی آرگومان‌ها، تولید اثر انگشت رمزنگاری‌شده، هدایت تصمیم به PolicyGate و مدیریت صف درخواست‌های معلق است.
- **`PolicyGate` & `PendingApprovalStore` (`core/security/policy_gate.py`):** مرجع انحصاری ارزیابی دسترسی. درخواست‌های تغییردهنده تحت `READ_ONLY_PLAN` بلافاصله رد (`DENY`) می‌شوند و در حالت `SANDBOX_WRITE` پس از تأیید در داشبورد، گرانت تک‌بار مصرف با اتصال به `task_id` و `action_fingerprint` صادر می‌گردد.
- **`TrustedExecutionRegistry` (`core/security/execution_context.py`):** اعتبارسنجی اتمیک و مصرف یک‌باره گرانت‌ها (`validate_and_consume`) را تضمین کرده و مانع از حملات Replay یا استفاده متقابل (Cross-tool / Cross-task) می‌شود.
- **Dashboard API (`nexus/interfaces/api/views.py`):** اندپوینت‌های `/security/permissions/pending/` و `/security/permissions/<id>/<action>/` با احراز هویت توکن مبتنی بر مقایسه زمانی ثابت (`secrets.compare_digest`) پیاده‌سازی شدند.

---

### 2. Sandbox Write Hardening
- در `core/agents/sandbox/launcher.py`، بررسی صوری متادیتا (`task.metadata.get("trusted_grant_id")`) به طور کامل با اعتبارسنجی رسمی در `TrustedExecutionRegistry` جایگزین شد. گرانت‌های جعلی یا تصادفی باعث تنزل خودکار وضعیت مونت به `READ_ONLY` می‌شوند.

---

### 3. Verification Test Evidence
- **`tests/core/test_agent_runtime_contract.py`:** 13 passed (قراردادهای زمان اجرا و اتصال به AzarkEvent)
- **`tests/core/test_opencode_acp_adapter.py`:** 13 passed (آداپتور ACP v1 و تفکیک استریم‌ها)
- **`tests/security/test_agent_sandbox.py`:** 10 passed (ایزولاسیون ساندباکس و اعتبارسنجی قطعی رجیستری برای مونت رایت)
- **`tests/security/test_agent_permission_bridge.py`:** 4 passed (ارزیابی خط‌مشی، نرمال‌سازی آرگومان‌ها، تایم‌اوت Fail-Closed و چرخه تصمیم‌گیری اپراتور)
- **`tests/security/test_dashboard_permissions_api.py`:** 3 passed (احراز هویت توکن، لیست درخواست‌های واقعی، صدور گرانت و جلوگیری از تصمیم‌گیری مکرر)

**Total Test Count:** **43 passing automated tests**

---

### 4. Prerequisites for AG-05
- زیرساخت پل مجوزها، PolicyGate و اعتبارسنجی ساندباکس کامل و آزموده شده است.
- سامانه آماده اتصال به هسته ارکستراتور هرمس در **AG-05 (HermesCore Agent Runtime Integration)** می‌باشد.

---
## FINAL VERDICT
# AG-04: COMPLETE
