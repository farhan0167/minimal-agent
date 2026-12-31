{% if skills %}
<skills>
The following skills are available. Call the `skill` tool with the skill name to load the full instructions:

{% for skill in skills %}
- {{ skill.name }}: {{ skill.description }}
{% endfor %}
</skills>

{% endif %}
