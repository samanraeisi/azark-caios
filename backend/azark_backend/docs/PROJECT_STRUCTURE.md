# AZARK OS Backend - Project Tree
```text
.
├── $TARGET_DIR
├── .github
│   └── agents
│       └── azark-auditor.agent.md
├── .vscode
│   └── extensions.json
├── _patch_history
│   ├── apply_fixes.py
│   ├── apply_gemini_25_pro.py
│   ├── apply_gemini_31_pro.py
│   ├── apply_gemini_36_flash.py
│   ├── apply_gemini_flash.py
│   ├── azark_server.py
│   ├── azark_shell.html
│   ├── calibrate_local_agent.py
│   ├── check_gemini_models.py
│   ├── docker-compose.override.yml
│   ├── fix_adapters.py
│   ├── fix_agent_dict.py
│   ├── fix_agent_id.py
│   ├── fix_agent_id_property.py
│   ├── fix_agent_output.py
│   ├── fix_agent_role.py
│   ├── fix_agent_signature.py
│   ├── fix_architect_execute.py
│   ├── fix_architect_indent.py
│   ├── fix_asyncio_loop.py
│   ├── fix_browser_vision.py
│   ├── fix_container_crash.py
│   ├── fix_container_hot.py
│   ├── fix_context.py
│   ├── fix_developer.py
│   ├── fix_gateway.py
│   ├── fix_gemini_model.py
│   ├── fix_hermes.py
│   ├── fix_import.py
│   ├── fix_indent.py
│   ├── fix_nexus_timeout.py
│   ├── fix_prompt.py
│   ├── fix_submit.py
│   ├── fix_webops_loop.py
│   ├── flush_and_optimize.py
│   ├── force_sync_container.py
│   ├── force_timeout.py
│   ├── hunt_120_timeout.py
│   ├── kill_loop.py
│   ├── list_live_models.py
│   ├── overwrite_hermes.py
│   ├── patch_adapter_native_llm.py
│   ├── patch_architect_exact.py
│   ├── patch_browser_traceback.py
│   ├── patch_developer_final.py
│   ├── patch_react.py
│   ├── patch_to_ollama.py
│   ├── probe_models.py
│   ├── repair_developer_agent.py
│   ├── restore_and_fix_architect.py
│   ├── safe_debug.py
│   ├── show_tool_error.py
│   └── switch_model.py
├── api
│   ├── v1
│   │   ├── __init__.py
│   │   ├── instruct_router.py
│   │   ├── models.py
│   │   └── websocket_router.py
│   ├── __init__.py
│   └── server.py
├── azark_data
│   └── vector_db
│       └── chroma.sqlite3
├── azark_workspace
│   ├── approved.txt
│   ├── ema_strategy.py
│   └── sample.txt
├── core
│   ├── agents
│   │   ├── __init__.py
│   │   ├── architect.py
│   │   ├── base.py
│   │   ├── developer.py
│   │   ├── exceptions.py
│   │   ├── interfaces.py
│   │   ├── registry.py
│   │   └── schemas.py
│   ├── brain
│   │   └── brain.py
│   ├── communication
│   │   ├── __init__.py
│   │   └── ws_manager.py
│   ├── economic_intelligence
│   │   ├── schemas.py
│   │   └── timeframe.py
│   ├── evaluation
│   │   ├── engine.py
│   │   └── schemas.py
│   ├── events
│   │   ├── __init__.py
│   │   ├── broker.py
│   │   ├── exceptions.py
│   │   └── local_broker.py
│   ├── learning
│   │   ├── compound.py
│   │   ├── consumer.py
│   │   ├── gateway.py
│   │   ├── interfaces.py
│   │   ├── metrics.py
│   │   ├── reflection.py
│   │   ├── repositories.py
│   │   ├── resolution.py
│   │   ├── runtime.py
│   │   └── schemas.py
│   ├── llm
│   │   ├── providers
│   │   │   ├── __init__.py
│   │   │   ├── airllm.py
│   │   │   ├── airllm_provider.py
│   │   │   ├── airllm_worker.py
│   │   │   ├── contracts.py
│   │   │   ├── dummy.py
│   │   │   └── ollama.py
│   │   ├── __init__.py
│   │   ├── base.py
│   │   ├── gateway.py
│   │   ├── manager.py
│   │   ├── rahc_schemas.py
│   │   ├── resource_governor.py
│   │   └── router.py
│   ├── memory
│   │   ├── __init__.py
│   │   ├── chroma_store.py
│   │   ├── database.py
│   │   ├── episodic.py
│   │   ├── fallbacks.py
│   │   ├── graph.py
│   │   ├── interfaces.py
│   │   ├── manager.py
│   │   ├── schemas.py
│   │   ├── semantic.py
│   │   └── stores.py
│   ├── perception
│   │   ├── sensors
│   │   │   └── os_sensor.py
│   │   ├── engine.py
│   │   └── interfaces.py
│   ├── resource_manager
│   │   └── governor.py
│   ├── security
│   │   ├── auth.py
│   │   ├── execution_context.py
│   │   ├── permissions.py
│   │   └── vault.py
│   ├── tools
│   │   ├── base.py
│   │   ├── browser_tool.py
│   │   ├── code_intelligence_tool.py
│   │   ├── economic_calendar_tool.py
│   │   ├── grep_search_tool.py
│   │   ├── read_file_tool.py
│   │   ├── registry.py
│   │   ├── schemas.py
│   │   ├── system_tools.py
│   │   ├── terminal_exec_tool.py
│   │   ├── webops_tool.py
│   │   ├── workspace_capabilities.py
│   │   ├── workspace_tool.py
│   │   └── write_file_tool.py
│   ├── world_model
│   │   └── state.py
│   ├── __init__.py
│   ├── interfaces.py
│   └── kernel.py
├── data
│   └── azark_memory.db
├── docs
│   ├── economic-intelligence
│   ├── AZARK_AUDIT_PROGRESS_REPORT.md
│   └── PROJECT_STRUCTURE.md
├── nexus
│   ├── application
│   │   ├── hermes
│   │   │   ├── __init__.py
│   │   │   └── core.py
│   │   ├── __init__.py
│   │   ├── execution.py
│   │   ├── gateway.py
│   │   └── memory.py
│   ├── domain
│   │   ├── __init__.py
│   │   ├── cognitive.py
│   │   ├── events.py
│   │   ├── exceptions.py
│   │   ├── execution.py
│   │   ├── interfaces.py
│   │   ├── memory.py
│   │   ├── providers.py
│   │   ├── state.py
│   │   └── tasks.py
│   ├── infrastructure
│   │   ├── adapters
│   │   │   ├── __init__.py
│   │   │   ├── browser_use_adapter.py
│   │   │   ├── core_memory.py
│   │   │   ├── local_code_intelligence.py
│   │   │   ├── local_context.py
│   │   │   ├── local_workspace.py
│   │   │   ├── mock_browser.py
│   │   │   ├── mock_trading.py
│   │   │   └── mock_voice.py
│   │   ├── persistence
│   │   │   ├── __init__.py
│   │   │   ├── models.py
│   │   │   └── repositories.py
│   │   └── __init__.py
│   ├── interfaces
│   │   ├── api
│   │   │   ├── __init__.py
│   │   │   ├── serializers.py
│   │   │   ├── urls.py
│   │   │   └── views.py
│   │   ├── websocket
│   │   │   ├── __init__.py
│   │   │   ├── consumers.py
│   │   │   └── routing.py
│   │   └── __init__.py
│   ├── __init__.py
│   └── main.py
├── plugins
│   ├── __init__.py
│   ├── base.py
│   ├── file_system.py
│   ├── file_system.py.bak
│   ├── interfaces.py
│   ├── manager.py
│   ├── mt5_plugin.py
│   └── system_tools.py
├── tests
│   ├── api
│   │   ├── test_instruct.py
│   │   ├── test_websocket.py
│   │   ├── test_websocket_stream.py
│   │   └── test_ws_auth.py
│   ├── core
│   │   ├── test_agent_sdk.py
│   │   ├── test_event_broker.py
│   │   ├── test_graph_memory.py
│   │   ├── test_llm_gateway.py
│   │   ├── test_memory_engine.py
│   │   ├── test_ollama_provider.py
│   │   ├── test_package2_governor.py
│   │   ├── test_package3_router.py
│   │   ├── test_package4_providers.py
│   │   ├── test_persistent_memory.py
│   │   ├── test_security.py
│   │   └── test_tool_calling.py
│   ├── economic_intelligence
│   │   └── test_deterministic_window.py
│   ├── integration
│   │   ├── test_browser_e2e.py
│   │   ├── test_code_intel_e2e.py
│   │   ├── test_context_e2e.py
│   │   ├── test_nexus_e2e.py
│   │   ├── test_package5_nexus_rahc.py
│   │   ├── test_trading_e2e.py
│   │   ├── test_voice_e2e.py
│   │   └── test_workspace_e2e.py
│   └── security
│       └── test_package1_security.py
├── .dockerignore
├── .env
├── .gitignore
├── apply_memory_patch.py
├── apply_patch.py
├── azark-backend.zip
├── azark_cli.py
├── discover_aei_repo.py
├── docker-compose.yml
├── Dockerfile
├── fix_agent_memory.py
├── fix_and_register_aei.py
├── fix_gateway_indent.py
├── fix_syntax.py
├── fix_tool_interface.py
├── main.py
├── patch_adapter.py
├── patch_and_test_memory.py
├── patch_auto_browser.py
├── patch_auto_llm.py
├── patch_browser_gemini.py
├── patch_cors.py
├── patch_inject_memory_to_agent.py
├── patch_memory_integration.py
├── pytest.ini
├── README.md
├── register_aei_agent.py
├── register_tool_in_gateway.py
├── repair_all.py
├── requirements.txt
├── roadmap_os.zip
├── run_tool_test.py
├── run_wave2.py
├── safe_memory_patch.py
├── send_test_request.py
├── setup_local_fallback.py
├── test_browser_lifecycle.py
├── test_direct_hermes.py
├── test_live_telemetry.py
├── test_mem.py
├── test_memory_lifecycle.py
├── test_task03_suite.py
├── test_ws_stream.py
└── ultimate_memory_fix.py
```