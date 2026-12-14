from core.skills import SkillRegistry, get_default_skill_registry


def test_default_catalog_loads_all_cherry_picked_skills():
    reg = SkillRegistry()
    all_skills = reg.list_skills()
    names = {s.name for s in all_skills}
    assert len(all_skills) >= 10
    expected = {
        "bilingual_intent_routing",
        "strict_tool_json",
        "deep_escalation_gate",
        "writing_plans",
        "systematic_debugging",
        "graph_first_architecture",
        "test_driven_development",
        "verification_before_completion",
        "mcp_builder",
        "tri_hybrid_memory_ops",
    }
    assert expected.issubset(names)


def test_tiny_and_fast_tiers_stay_compact_and_isolated():
    reg = get_default_skill_registry()
    tiny_selected = reg.select_skills("فایل رو بخون و ابزار مناسب رو با JSON صدا بزن", tier="tiny")
    assert tiny_selected
    for s in tiny_selected:
        assert "tiny" in s.tiers
        assert s.estimated_tokens <= 200
    assert sum(s.estimated_tokens for s in tiny_selected) <= 380


def test_deep_tier_selects_debugging_and_graph_skills():
    reg = get_default_skill_registry()
    selected = reg.select_skills(
        "Fix a crash bug in NexusGateway architecture and trace dependencies before refactor",
        tier="deep",
    )
    names = [s.name for s in selected]
    assert "systematic_debugging" in names
    assert "graph_first_architecture" in names


def test_agent_tier_renders_verification_and_memory_playbooks():
    reg = get_default_skill_registry()
    block = reg.render_skill_block(
        "Query postgres 15432 and qdrant 16333 memory, write pytest tests and verify done",
        tier="agent",
    )
    assert "## ACTIVE AZARK SKILLS" in block
    assert "tri_hybrid_memory_ops" in block
    assert "verification_before_completion" in block or "test_driven_development" in block
