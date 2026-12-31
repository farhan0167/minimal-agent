{% if workspace.root or workspace.has_files %}
<workspace>
{% if workspace.root %}
Working directory: {{ workspace.root }}
Platform: {{ workspace.platform }}
{% endif %}
{% if workspace.has_files %}
File paths: relative to the root of your files, such as notes/todo.md
{% endif %}
Date: {{ workspace.date }}
{% if workspace.has_files %}
Is git repo: {{ "yes" if workspace.is_git else "no" }}
{% endif %}
</workspace>

{% endif %}
