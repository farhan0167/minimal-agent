{% if git_status %}
<git_status>
As of the start of this session. Run git to check the current state.
{% if git_status.branch %}
Branch: {{ git_status.branch }}
{% endif %}
{% if git_status.status %}

Status:
{% for line in git_status.status %}
{{ line }}
{% endfor %}
{% if git_status.more %}
... ({{ git_status.more }} more)
{% endif %}
{% endif %}
{% if git_status.commits %}

Recent commits:
{% for commit in git_status.commits %}
{{ commit }}
{% endfor %}
{% endif %}
</git_status>

{% endif %}
