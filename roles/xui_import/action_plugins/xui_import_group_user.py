"""Apply the trusted group login at inventory precedence for this import host."""
from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    _requires_connection = False
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        # hostvars[name] includes inherited group settings. Consult the inventory
        # host itself to distinguish those from an explicit host-level login.
        name = task_vars["inventory_hostname"]
        inventory = self._task.get_variable_manager()._inventory
        if "ansible_user" not in inventory.get_host(name).get_vars():
            # Use add_host's in-memory update so play/task/extra vars still win.
            result["add_host"] = dict(host_name=name, groups=[],
                                      host_vars={"ansible_user": self._task.args["user"]})
        return result
