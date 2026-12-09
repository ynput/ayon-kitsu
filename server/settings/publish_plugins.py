from ayon_server.settings import BaseSettingsModel, SettingsField


class CollectFamilyAdvancedFilterModel(BaseSettingsModel):
    _layout = "expanded"
    families: list[str] = SettingsField(
        default_factory=list,
        title="Additional Families",
        description=(
            "All of these families must be present on the instance for the"
            " filter to apply. When several filters match, the one listing"
            " the most families wins."
        ),
    )
    add_kitsu_family: bool = SettingsField(
        True,
        title="Add Kitsu Family",
        description="Value overriding the profile when this filter matches.",
    )


class CollectFamilyProfile(BaseSettingsModel):
    _layout = "expanded"
    host_names: list[str] = SettingsField(
        default_factory=list,
        title="Host names",
        description="Hosts the profile applies to. Empty matches any host.",
    )
    product_base_types: list[str] = SettingsField(
        default_factory=list,
        title="Families",
        description=(
            "Product base types the profile applies to. Empty matches any."
            " Instances without a base type are matched on their product"
            " type instead."
        ),
    )
    task_types: list[str] = SettingsField(
        default_factory=list,
        title="Task types",
    )
    task_names: list[str] = SettingsField(
        default_factory=list,
        title="Task names",
        description="Task names the profile applies to. Empty matches any.",
    )
    add_kitsu_family: bool = SettingsField(
        True,
        title="Add Kitsu Family",
        description=(
            "Add the 'kitsu' family to matching instances, which is what"
            " makes them integrate to Kitsu on publish."
        ),
    )
    advanced_filtering: list[CollectFamilyAdvancedFilterModel] = SettingsField(
        title="Advanced adding if additional families present",
        default_factory=list,
        description=(
            "Take the decision again on all the instance families rather"
            " than on its base type alone, e.g. to catch editorial"
            " instances carrying 'review'."
        ),
    )


class CollectKitsuFamilyPluginModel(BaseSettingsModel):
    _isGroup = True
    enabled: bool = True
    profiles: list[CollectFamilyProfile] = SettingsField(
        default_factory=list,
        title="Profiles",
    )


def _status_change_cond_enum():
    return [
        {"value": "equal", "label": "Equal"},
        {"value": "not_equal", "label": "Not equal"},
    ]


class StatusChangeCondition(BaseSettingsModel):
    condition: str = SettingsField(
        "equal", enum_resolver=_status_change_cond_enum, title="Condition"
    )
    short_name: str = SettingsField("", title="Short name")


class StatusChangeFamilyRequirementModel(BaseSettingsModel):
    condition: str = SettingsField(
        "equal", enum_resolver=_status_change_cond_enum, title="Condition"
    )
    product_type: str = SettingsField("", title="Family")


class StatusChangeConditionsModel(BaseSettingsModel):
    status_conditions: list[StatusChangeCondition] = SettingsField(
        default_factory=list,
        title="Status conditions",
        description=(
            "The current Kitsu task status must satisfy every condition for"
            " the status to change. Short names are compared without case."
        ),
    )
    family_requirements: list[StatusChangeFamilyRequirementModel] = SettingsField(
        default_factory=list,
        title="Family requirements",
        description=(
            "Match product types and primary families across all enabled"
            " publish instances. When requirements are configured, at least"
            " one must match for the status to change."
        ),
    )


class CustomCommentTemplateModel(BaseSettingsModel):
    """Kitsu supports markdown and here you can create a custom comment template.

    You can use data from your publishing instance's data.
    """

    enabled: bool = SettingsField(True)
    comment_template: str = SettingsField(
        "",
        widget="textarea",
        title="Custom comment",
        description=(
            "Every {key} is replaced by the matching key of the publish"
            " instance data. An unknown key renders as an empty string."
        ),
    )


class IntegrateKitsuNotes(BaseSettingsModel):
    set_status_note: bool = SettingsField(
        False,
        title="Set status on note",
        description="Change the Kitsu task status when the note is posted.",
    )
    note_status_shortname: str = SettingsField(
        "",
        title="Note shortname",
        description=(
            "Short name of the Kitsu status to set. It must match the Kitsu"
            " spelling exactly, the lookup is case sensitive."
        ),
    )
    status_change_conditions: StatusChangeConditionsModel = SettingsField(
        default_factory=StatusChangeConditionsModel,
        title="Status change conditions"
    )
    custom_comment_template: CustomCommentTemplateModel = SettingsField(
        default_factory=CustomCommentTemplateModel,
        title="Custom Comment Template",
    )

class IntegrateKitsuReviews(BaseSettingsModel):
    normalize_movie: bool = SettingsField(
        False,
        title="Normalize movie",
        description=(
            "When enabled, Kitsu will transcode uploaded movie previews"
            " for web playback."
        ),
    )
    match_version_number: bool = SettingsField(
        False,
        title="Match version number",
        description=(
            "Set Kitsu note revision to match AYON version number.\n\n"
            "Note: If enabled avoid uploading reviewables directly"
            " into Kitsu without passing through AYON, as this can desynchronize"
            " product version and revision number and cause errors during publish."
        )
    )

class PublishPlugins(BaseSettingsModel):
    CollectKitsuFamily: CollectKitsuFamilyPluginModel = SettingsField(
        default_factory=CollectKitsuFamilyPluginModel,
        title="Collect Kitsu Family"
    )
    IntegrateKitsuNote: IntegrateKitsuNotes = SettingsField(
        default_factory=IntegrateKitsuNotes,
        title="Integrate Kitsu Note"
    )
    IntegrateKitsuReview: IntegrateKitsuReviews = SettingsField(
        default_factory=IntegrateKitsuReviews,
        title="Integrate Kitsu Review"
    )


PUBLISH_DEFAULT_VALUES = {
    "CollectKitsuFamily": {
        "enabled": True,
        "profiles": [
            {
                "host_names": [
                    "traypublisher"
                ],
                "product_base_types": [],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "traypublisher"
                ],
                "product_base_types": [
                    "matchmove",
                    "shot"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": False,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "traypublisher"
                ],
                "product_base_types": [
                    "plate",
                    "review",
                    "audio"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": False,
                "advanced_filtering": [
                    {
                        "families": [
                            "clip",
                            "review"
                        ],
                        "add_kitsu_family": True
                    }
                ]
            },
            {
                "host_names": [
                    "maya"
                ],
                "product_base_types": [
                    "model",
                    "setdress",
                    "animation",
                    "look",
                    "rig",
                    "camera"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "tvpaint"
                ],
                "product_base_types": [
                    "renderPass"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": False,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "tvpaint"
                ],
                "product_base_types": [],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "nuke"
                ],
                "product_base_types": [
                    "write",
                    "render",
                    "prerender"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": False,
                "advanced_filtering": [
                    {
                        "families": [
                            "review"
                        ],
                        "add_kitsu_family": True
                    }
                ]
            },
            {
                "host_names": [
                    "aftereffects"
                ],
                "product_base_types": [
                    "render",
                    "workfile"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "flame"
                ],
                "product_base_types": [
                    "plate",
                    "take"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "houdini"
                ],
                "product_base_types": [
                    "usd"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            },
            {
                "host_names": [
                    "photoshop"
                ],
                "product_base_types": [
                    "review"
                ],
                "task_types": [],
                "task_names": [],
                "add_kitsu_family": True,
                "advanced_filtering": []
            }
        ]
    },
    "IntegrateKitsuNote": {
        "set_status_note": False,
        "note_status_shortname": "wfa",
        "status_change_conditions": {
            "status_conditions": [],
            "family_requirements": [],
        },
        "custom_comment_template": {
            "enabled": False,
            "comment_template": """{comment}

|  |  |
|--|--|
| version | `{version}` |
| family | `{family}` |
| name | `{name}` |""",
        },
    },
    "IntegrateKitsuReview": {
        "normalize_movie": True,
        "match_version_number": True,
    },
}
