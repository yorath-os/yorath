"""PDP scenarios: entities and expected decisions. Shared by unit and group tests."""

import uuid

from yorath.control.agents.loader import SlotKind, SlotSpec
from yorath.control.deployments.bindings import Bindings, BoundOperation, BoundSlot
from yorath.control.model import (
    Agent,
    AgentMode,
    AssetKind,
    DataAsset,
    DataClass,
    Hosting,
    ModelProvider,
    ModelResource,
    ServiceAccount,
    User,
)
from yorath.enforcement import entities as E
from yorath.enforcement.pdp import AuthzRequest, EntityRef

PDP_NAMESPACE = uuid.UUID("019ac000-0000-7000-8000-0000000000aa")  # the set of the cases


def user(login, role, department, manager=None, **attrs):
    return User(
        id=uuid.uuid7(),
        login=login,
        display_name=login,
        role=role,
        department=department,
        manager_id=manager.id if manager else None,
        attributes=attrs,
    )


def agent(name, mode):
    return Agent(id=uuid.uuid7(), name=name, display_name=name, hosting=Hosting.MANAGED, mode=mode,
                 runtime_type_id=uuid.uuid7())  # fmt: skip


def data_slot(name, operations, max_class, assets):
    spec = SlotSpec(kind=SlotKind.DATA, operations=operations, max_class=max_class)
    return BoundSlot(name, spec, assets=tuple(a.id for a in assets))


PUBLIC, INTERNAL, CONFIDENTIAL, RESTRICTED = 0, 1, 2, 3


DA = agent("document-assistant", AgentMode.DELEGATED)
RESEARCH = agent("research-agent", AgentMode.DELEGATED)
PAGEY = agent("pagey", AgentMode.AUTONOMOUS)


def asset(name, data_class, roles=(), departments=(), kind=AssetKind.DOCUMENTS, owner=None):
    return DataAsset(
        id=uuid.uuid7(),
        name=name,
        kind=kind,
        data_class=data_class,
        access_rules={"roles": list(roles), "departments": list(departments)},
        owner_id=owner.id if owner else None,
    )


ALEX = user("alex", "owner", "")


SOKOLOV = user("sokolov", "manager", "top")


LEBEDEV = user("lebedev", "manager", "dev", SOKOLOV)


EGOROV = user("egorov", "manager", "fin", SOKOLOV)


IVANOV = user("ivanov", "employee", "dev", LEBEDEV)


PETROVA = user("petrova", "employee", "dev", LEBEDEV)


ORLOVA = user("orlova", "hrbp", "hr", SOKOLOV, assigned_departments=["dev", "sales"])


VOLKOVA = user("volkova", "employee", "fin", EGOROV)


USERS = [ALEX, SOKOLOV, LEBEDEV, EGOROV, IVANOV, PETROVA, ORLOVA, VOLKOVA]


HR_ROLES = ["employee", "manager", "hrbp", "hr_admin"]


VACATIONS = asset("hr-vacations", DataClass.CONFIDENTIAL, HR_ROLES, kind=AssetKind.RECORDS)


HR_POLICY = asset("hr-policy", DataClass.INTERNAL, HR_ROLES)


TEAM_DOCS = asset("team-docs", DataClass.INTERNAL, ["employee", "manager"], owner=LEBEDEV)


FIN_DOCS = asset("fin-docs", DataClass.INTERNAL, departments=["fin"])


REC_IVANOV = uuid.uuid7()


REC_VOLKOVA = uuid.uuid7()


# the slots of the Deployments: what each agent may reach (decision 48)
DOCS = data_slot(
    "docs", ["search", "read"], DataClass.CONFIDENTIAL, [HR_POLICY, TEAM_DOCS, FIN_DOCS]
)
RECORDS = data_slot("records", ["query"], DataClass.CONFIDENTIAL, [VACATIONS])
# the same table through a slot with a lower ceiling: the slot, not the source, caps the class
NOTES = data_slot("notes", ["query"], DataClass.INTERNAL, [VACATIONS])
MODEL = BoundSlot("model", SlotSpec(kind=SlotKind.MODEL), models=("local-default",))
DA_BINDINGS = Bindings(
    {"docs": DOCS, "records": RECORDS, "model": MODEL,
     "research": BoundSlot("research", SlotSpec(kind=SlotKind.AGENT), agents=("research-agent",))}
)  # fmt: skip
RESEARCH_BINDINGS = Bindings(
    {"model": MODEL, "web": BoundSlot("web", SlotSpec(kind=SlotKind.TOOL, max_class=DataClass.INTERNAL), operations=(BoundOperation("yorath", "web_search"),))}
)  # fmt: skip
PAGEY_BINDINGS = Bindings(
    {
        "model": MODEL,
        "git": BoundSlot(
            "git", SlotSpec(kind=SlotKind.TOOL), operations=(BoundOperation("yorath", "git"),)
        ),
    }
)


PAGEY_SVC = ServiceAccount(
    id=uuid.uuid7(), display_name="pagey-svc", owner_user_id=ALEX.id, agent_id=PAGEY.id
)


LOCAL = ModelResource(name="local-default", provider=ModelProvider.OLLAMA, model_id="gemma4:e2b",
                      allowed_data_classes=[c.value for c in DataClass])  # fmt: skip


OPENROUTER = ModelResource(name="openrouter-gpt", provider=ModelProvider.OPENROUTER,
                           model_id="openai/gpt", allowed_data_classes=["public", "internal"])  # fmt: skip


ENTITIES = [
    *(E.user_entity(u, frozenset()) for u in USERS),
    E.service_account_entity(PAGEY_SVC, "pagey"),
    *(E.data_asset_entity(a) for a in [VACATIONS, HR_POLICY, TEAM_DOCS, FIN_DOCS]),
    E.record_entity(
        VACATIONS.id,
        REC_IVANOV,
        DataClass.CONFIDENTIAL,
        employee_id=IVANOV.id,
        department="dev",
        manager_id=LEBEDEV.id,
    ),  # fmt: skip
    E.record_entity(
        VACATIONS.id,
        REC_VOLKOVA,
        DataClass.CONFIDENTIAL,
        employee_id=VOLKOVA.id,
        department="fin",
        manager_id=EGOROV.id,
    ),  # fmt: skip
    E.agent_entity(DA, DA_BINDINGS),
    E.agent_entity(RESEARCH, RESEARCH_BINDINGS),
    E.agent_entity(PAGEY, PAGEY_BINDINGS),
    E.slot_entity(DOCS),
    E.slot_entity(RECORDS),
    E.slot_entity(NOTES),
    E.model_entity(LOCAL),
    E.model_entity(OPENROUTER),
    E.tool_entity("search_docs"),
    E.tool_entity("web_search"),
    E.tool_entity("git"),
]


def U(u):
    return EntityRef(type="User", id=str(u.id))


def R(rec):
    return EntityRef(type="Record", id=str(rec))


def D(a):
    return EntityRef(type="DataAsset", id=str(a.id))


def req(principal, action, resource, agent="document-assistant", context_class=INTERNAL, slot=None):
    extra = {"slot": E.slot_ref(slot)} if slot is not None else {}
    return AuthzRequest.build(
        principal, action, resource, namespace_id=PDP_NAMESPACE, agent=agent,
        context_class=context_class, **extra,
    )  # fmt: skip


SCENARIOS = [
    # criterion 4: one question, different answers
    ("ivanov-own-record", req(U(IVANOV), "query_record", R(REC_IVANOV), slot=RECORDS), True, ["employee-own-record"]),
    ("petrova-foreign-record", req(U(PETROVA), "query_record", R(REC_IVANOV), slot=RECORDS), False, []),
    ("lebedev-direct-report", req(U(LEBEDEV), "query_record", R(REC_IVANOV), slot=RECORDS), True, ["manager-direct-reports"]),
    ("lebedev-other-department", req(U(LEBEDEV), "query_record", R(REC_VOLKOVA), slot=RECORDS), False, []),
    ("orlova-assigned-dev", req(U(ORLOVA), "query_record", R(REC_IVANOV), slot=RECORDS), True, ["hrbp-assigned-departments"]),
    ("orlova-not-assigned-fin", req(U(ORLOVA), "query_record", R(REC_VOLKOVA), slot=RECORDS), False, []),
    ("owner-reads-any-record", req(U(ALEX), "query_record", R(REC_VOLKOVA), slot=RECORDS), True, ["owner-reads-all"]),
    # intersection: the user may, the agent may not (no slot of its Deployment binds the source)
    ("ivanov-via-research-agent", req(U(IVANOV), "query_record", R(REC_IVANOV), agent="research-agent"),
     False, ["asset-not-bound-to-slot"]),
    ("owner-via-research-agent", req(U(ALEX), "read_doc", D(TEAM_DOCS), agent="research-agent"),
     False, ["asset-not-bound-to-slot"]),
    ("owner-team-docs-through-records-slot", req(U(ALEX), "read_doc", D(TEAM_DOCS), slot=RECORDS),
     False, ["asset-not-bound-to-slot"]),
    ("ivanov-own-record-through-internal-slot", req(U(IVANOV), "query_record", R(REC_IVANOV), slot=NOTES),
     False, ["slot-class-ceiling"]),
    ("hrbp-team-docs-role-missing", req(U(ORLOVA), "read_doc", D(TEAM_DOCS), slot=DOCS), False, []),
    ("volkova-fin-docs-by-department", req(U(VOLKOVA), "read_doc", D(FIN_DOCS), slot=DOCS),
     True, ["doc-by-department"]),
    ("lebedev-owns-team-docs", req(U(LEBEDEV), "read_doc", D(TEAM_DOCS), slot=DOCS),
     True, ["doc-by-role", "doc-owner"]),
    # agent tools
    ("ivanov-search-docs", req(U(IVANOV), "use_tool", EntityRef(type="Tool", id="search_docs")), True, ["tools-for-everyone"]),
    ("ivanov-web-search-via-da", req(U(IVANOV), "use_tool", EntityRef(type="Tool", id="web_search")),
     False, ["agent-tool-not-allowed"]),
    # criterion 6: model and context class
    ("da-local-confidential", req(U(IVANOV), "call_model", EntityRef(type="Model", id="local-default"),
                                  context_class=CONFIDENTIAL), True, ["model-allowed-class"]),
    ("da-openrouter-confidential", req(U(IVANOV), "call_model", EntityRef(type="Model", id="openrouter-gpt"),
                                       context_class=CONFIDENTIAL), False, []),
    ("da-openrouter-internal", req(U(IVANOV), "call_model", EntityRef(type="Model", id="openrouter-gpt"),
                                   context_class=INTERNAL), True, ["model-allowed-class"]),
    # criterion 5: inter-agent route
    ("da-to-research-internal", req(U(IVANOV), "invoke_agent", EntityRef(type="Agent", id="research-agent"),
                                    context_class=INTERNAL), True, ["agent-to-agent"]),
    ("da-to-research-confidential", req(U(IVANOV), "invoke_agent", EntityRef(type="Agent", id="research-agent"),
                                        context_class=CONFIDENTIAL), False, []),
    ("research-to-da-not-allowed", req(U(IVANOV), "invoke_agent", EntityRef(type="Agent", id="document-assistant"),
                                       agent="research-agent", context_class=PUBLIC), False, []),
    # service account: only through its own agent
    ("pagey-svc-git-via-pagey", req(EntityRef(type="ServiceAccount", id=str(PAGEY_SVC.id)), "use_tool",
                                    EntityRef(type="Tool", id="git"), agent="pagey"), True, ["tools-for-everyone"]),
    ("pagey-svc-via-other-agent", req(EntityRef(type="ServiceAccount", id=str(PAGEY_SVC.id)), "use_tool",
                                      EntityRef(type="Tool", id="search_docs")), False,
     ["service-account-own-agent"]),
]  # fmt: skip
