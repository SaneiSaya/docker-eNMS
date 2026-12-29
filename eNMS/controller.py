from collections import Counter, defaultdict
from contextlib import redirect_stdout
from datetime import datetime
from difflib import unified_diff
from dramatiq import actor
from flask import current_app
from flask_login import current_user
from functools import wraps
from git import Repo
from io import BytesIO, StringIO
from ipaddress import IPv4Network
from json import dump, dumps, load
from logging import getLogger, info
from operator import attrgetter, itemgetter
from os import getenv, listdir, makedirs, scandir
from os.path import exists
from pathlib import Path
from re import search, sub
from requests import get as http_get
from ruamel import yaml
from shutil import rmtree
from sqlalchemy import and_, cast, or_, String
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import aliased
from sqlalchemy.sql.expression import true
from subprocess import Popen
from tarfile import open as open_tar
from threading import current_thread, Thread
from traceback import format_exc
from uuid import uuid4
from xlrd import open_workbook
from xlrd.biffh import XLRDError
from xlwt import Workbook

from eNMS.database import db
from eNMS.session_cleanup import worker_session
from eNMS.forms import form_factory
from eNMS.migration_yaml import load_migration_yaml
from eNMS.import_compatibility import (
    EXPORT_SCHEMA_VERSION, ImportCompatibilityError, audit_label, failure_report, read_archive,
    read_folder, validate_import,
)
from eNMS.environment import env
from eNMS.environment_migration import (
    prepare_environment, resolve_choices, review_state, review_token,
)
from eNMS.variables import vs
from eNMS.workflow_migration_review import (
    annotate_unverified_orphan_candidates, exclude_verified_orphans, load_staged_orphan_evidence,
    report_orphan_exclusions,
)


class Controller:
    def _initialize(self, first_init):
        if not first_init:
            return
        self._migration_import(
            None, "migrations",
            name=vs.settings["app"].get("startup_migration", "default"),
            import_export_types=db.import_export_models,
        )
        self.get_git_content(force_update=True)
        self.scan_folder()

    def _register_endpoint(self, func):
        setattr(self, func.__name__, func)

        @wraps(func)
        def wrapper(*args, **kwargs):
            return func(*args, **kwargs)

        return wrapper

    def add_edge(self, workflow_id, subtype, source, destination):
        workflow = db.fetch("workflow", id=workflow_id, rbac="edit")
        workflow_edge = self.update(
            "workflow_edge",
            rbac=None,
            **{
                "name": vs.get_time(),
                "workflow": workflow_id,
                "subtype": subtype,
                "source": source,
                "destination": destination,
            },
        )
        workflow.update_last_modified_properties()
        db.session.commit()
        return {"update_time": workflow.last_modified, **workflow_edge}

    def add_instances_in_bulk(self, **kwargs):
        target = db.fetch(kwargs["relation_type"], id=kwargs["relation_id"])
        if target.type == "pool" and not target.manually_defined:
            return {"alert": "Adding objects to a dynamic pool is not allowed."}
        model, property = kwargs["model"], kwargs["property"]
        instances = set(db.objectify(model, kwargs["instances"]))
        if kwargs["names"]:
            for name in [instance.strip() for instance in kwargs["names"].split(",")]:
                instance = db.fetch(model, allow_none=True, name=name)
                if not instance:
                    return {"alert": f"{model.capitalize()} '{name}' does not exist."}
                instances.add(instance)
        instances = instances - set(getattr(target, property))
        for instance in instances:
            getattr(target, property).append(instance)
        target.last_modified = vs.get_time()
        target.last_modified_by = current_user.name
        return {"number": len(instances), "target": target.base_properties}

    def add_objects_to_network(self, network_id, **kwargs):
        network = db.fetch("network", id=network_id)
        result = {"nodes": [], "links": []}
        nodes = set(db.objectify("node", kwargs["nodes"]))
        links = set(db.objectify("link", kwargs["links"]))
        for pool in db.objectify("pool", kwargs["pools"]):
            nodes |= set(pool.devices)
            links |= set(pool.links)
        if kwargs["add_connected_nodes"]:
            for link in links:
                nodes |= {link.source, link.destination}
        if kwargs["add_connected_links"]:
            for node in nodes:
                links |= set(node.get_neighbors("link"))
        for node in nodes:
            if not node or node in network.nodes or node == network:
                continue
            result["nodes"].append(node.serialized)
            network.nodes.append(node)
        for link in links:
            if link in network.links:
                continue
            if (
                link.source not in network.nodes
                or link.destination not in network.nodes
            ):
                continue
            result["links"].append(link.serialized)
            network.links.append(link)
        return result

    def bulk_deletion(self, table, **kwargs):
        instances = self.filtering(table, properties=["id"], **kwargs)
        for instance in instances:
            db.delete(table, id=instance.id)
        return len(instances)

    def bulk_edit(self, table, **kwargs):
        instances = kwargs.pop("id").split("-")
        for instance_id in instances:
            instance = db.factory(table, id=instance_id)
            for property, value in kwargs.items():
                if not kwargs.get(f"bulk-edit-{property}"):
                    continue
                edit_mode = kwargs.get(f"{property}-edit-mode")
                if not edit_mode:
                    setattr(instance, property, value)
                else:
                    current_value = getattr(instance, property)
                    related_model = vs.relationships[table][property]["model"]
                    objects = db.objectify(related_model, value)
                    if edit_mode == "set":
                        setattr(instance, property, objects)
                    else:
                        for obj in objects:
                            if edit_mode == "append" and obj not in current_value:
                                current_value.append(obj)
                            elif edit_mode == "remove" and obj in current_value:
                                current_value.remove(obj)
        return len(instances)

    def bulk_removal(
        self,
        table,
        target_type,
        target_id,
        target_property,
        **kwargs,
    ):
        target = db.fetch(target_type, id=target_id)
        if target.type == "pool" and not target.manually_defined:
            return {"alert": "Removing objects from a dynamic pool is an allowed."}
        instances = self.filtering(table, bulk="object", **kwargs)
        for instance in instances:
            getattr(target, target_property).remove(instance)
        return len(instances)

    def calendar_init(self, type):
        results, properties = {}, ["id", "name", "runtime", "service_properties"]
        for instance in db.fetch_all(type):
            if getattr(instance, "workflow", None):
                continue
            date = getattr(instance, "next_run_time" if type == "task" else "runtime")
            python_month = search(r".*-(\d{2})-.*", date)
            if not python_month:
                continue
            month = "{:02}".format((int(python_month.group(1)) - 1) % 12)
            start = [
                int(i)
                for i in sub(
                    r"(\d+)-(\d+)-(\d+) (\d+):(\d+).*",
                    r"\1," + month + r",\3,\4,\5",
                    date,
                ).split(",")
            ]
            instance_properties = instance.get_properties(include=properties)
            results[instance.name] = {"start": start, **instance_properties}
        return results

    def clear_results(self, service_id):
        for result in db.fetch(
            "run", all_matches=True, allow_none=True, service_id=service_id
        ):
            db.session.delete(result)

    def compare(self, type, id, v1, v2, context_lines):
        if type in ("result", "device_result"):
            first = vs.dict_to_string(getattr(db.fetch("result", id=v1), "result"))
            second = vs.dict_to_string(getattr(db.fetch("result", id=v2), "result"))
        else:
            device = db.fetch("device", id=id)
            result1 = self.get_git_network_data(device.name, v1)
            result2 = self.get_git_network_data(device.name, v2)
            v1, v2 = result1["datetime"], result2["datetime"]
            first, second = result1["result"][type], result2["result"][type]
        return "\n".join(
            unified_diff(
                first.splitlines(),
                second.splitlines(),
                fromfile=f"V1 ({v1})",
                tofile=f"V2 ({v2})",
                lineterm="",
                n=int(context_lines),
            )
        )

    def copy_service_in_workflow(self, workflow_id, **kwargs):
        service_sets = list(set(kwargs["services"].split(",")))
        service_instances = db.objectify("service", service_sets)
        workflow = db.fetch("workflow", id=workflow_id, rbac="edit")
        services, errors, shallow_copy = [], [], kwargs["mode"] == "shallow"
        for service in service_instances:
            if shallow_copy and not service.shared:
                errors.append(f"'{service.name}' is not a shared service.")
            elif shallow_copy and service in workflow.services:
                errors.append(f"This workflow already contains '{service.name}'.")
            elif service.scoped_name == "Placeholder" and not shallow_copy:
                errors.append("Deep Copy cannot be used for the placeholder service.")
        if errors:
            return {"alert": errors}
        for service in service_instances:
            if kwargs["mode"] == "deep":
                service = service.duplicate(workflow)
            else:
                workflow.services.append(service)
            services.append(service)
        workflow.update_last_modified_properties()
        db.session.commit()
        return {
            "services": [service.serialized for service in services],
            "update_time": workflow.last_modified,
        }

    def count_models(self):
        active_service, active_workflow = 0, 0
        for run in db.fetch_all("run", rbac=None, status="Running"):
            active_service += 1
            active_workflow += run.service.type == "workflow"
        return {
            "counters": {
                model: db.query(model, rbac=None)
                .with_entities(vs.models[model].id)
                .count()
                for model in vs.properties["dashboard"]
            },
            "active": {
                "service": active_service,
                "task": len(db.fetch_all("task", rbac=None, is_active=True)),
                "workflow": active_workflow,
            },
            "properties": {
                model: self.counters(vs.properties["dashboard"][model][0], model)
                for model in vs.properties["dashboard"]
            },
        }

    def counters(self, property, model):
        return Counter(v for v, in db.query(model, properties=[property], rbac=None))

    def create_label(self, type, id, x, y, label_id, **kwargs):
        workflow = db.fetch(type, id=id, rbac="edit")
        label_id = str(uuid4()) if label_id == "undefined" else label_id
        label = {
            "positions": [x, y],
            "content": kwargs["text"],
            "alignment": kwargs["alignment"],
            "size": kwargs["size"],
        }
        workflow.labels[label_id] = label
        return {"id": label_id, **label}

    def database_deletion(self, **kwargs):
        db.delete_all(*kwargs["deletion_types"])

    def delete_instance(self, model, instance_id):
        try:
            return db.delete(model, id=instance_id)
        except Exception as exc:
            return {"alert": f"Unable to delete {model} ({exc})"}

    def delete_builder_selection(self, type, id, **selection):
        instance = db.fetch(type, id=id)
        instance.update_last_modified_properties()
        instance.check_restriction_to_owners("edit")
        for edge_id in selection["edges"]:
            if type == "workflow":
                db.delete("workflow_edge", id=edge_id)
            else:
                instance.links.remove(db.fetch("link", id=edge_id))
        for node_id in selection["nodes"]:
            if isinstance(node_id, str):
                instance.labels.pop(node_id)
            elif type == "network":
                instance.nodes.remove(db.fetch("node", id=node_id))
            else:
                service = db.fetch("service", rbac="edit", id=node_id)
                if not service.shared:
                    db.delete_instance(service)
                else:
                    instance.services.remove(service)
        return instance.last_modified

    def edit_file(self, filepath):
        scoped_path = filepath.replace(">", "/")
        file = db.fetch("file", path=scoped_path)
        try:
            with open(f"{vs.file_path}{scoped_path}") as file:
                return file.read()
        except FileNotFoundError:
            file.status = "Not Found"
            return {"error": "File not found on disk."}
        except UnicodeDecodeError:
            return {"error": "Cannot read file (unsupported type)."}

    def export_service(self, service_id):
        service = db.fetch("service", id=service_id)
        path = Path(vs.path / "files" / "services" / service.filename)
        path.mkdir(parents=True, exist_ok=True)
        services = (
            set(service.deep_services) if service.type == "workflow" else [service]
        )
        exclude = ("target_devices", "target_pools", "pools", "events")
        services = [
            service.to_dict(export=True, private_properties=True, exclude=exclude)
            for service in services
        ]
        with open(path / "service.yaml", "w") as file:
            yaml.dump(services, file, default_style='"')
        if service.type == "workflow":
            edges = [edge.to_dict(export=True) for edge in service.deep_edges]
            with open(path / "workflow_edge.yaml", "w") as file:
                yaml.dump(edges, file, default_style='"')
        with open(path / "metadata.yaml", "w") as file:
            metadata = {
                "version": vs.server_version,
                "schema_version": EXPORT_SCHEMA_VERSION,
                "secret_encoding": "fernet" if env.fernet_encryption else "base64",
                "export_time": datetime.now(),
                "service": service.name,
            }
            yaml.dump(metadata, file)
        with open_tar(f"{path}.tgz", "w:gz") as tar:
            tar.add(path, arcname=service.filename)
        rmtree(path, ignore_errors=True)
        return path

    def export_services(self, **kwargs):
        if kwargs["parent-filtering"] == "true":
            kwargs["workflows_filter"] = "empty"
        for service in self.filtering("service", properties=["id"], form=kwargs):
            self.export_service(service.id)

    def filtering_base_constraints(self, model, **kwargs):
        table, constraints = vs.models[model], []
        constraint_dict = {**kwargs.get("form", {}), **kwargs.get("constraints", {})}
        for property in vs.model_properties[model]:
            value, row = constraint_dict.get(property), getattr(table, property)
            filter_value = constraint_dict.get(f"{property}_filter")
            if not value and filter_value != "empty":
                continue
            if value in ("bool-true", "bool-false"):
                constraint = row == (value == "bool-true")
            elif filter_value == "equality":
                constraint = row == value
            elif filter_value == "empty":
                constraint = row == ""
            elif not filter_value or filter_value == "inclusion":
                constraint = row.contains(value, autoescape=isinstance(value, str))
            else:
                constraint = cast(row, String()).regexp_match(value)
            if constraint_dict.get(f"{property}_invert"):
                constraint = ~constraint
            constraints.append(constraint)
        return constraints

    def filtering_relationship_constraints(self, query, model, **kwargs):
        table = vs.models[model]
        constraint_dict = {**kwargs.get("form", {}), **kwargs.get("constraints", {})}
        for related_model, relation_properties in vs.relationships[model].items():
            related_table = aliased(vs.models[relation_properties["model"]])
            match = constraint_dict.get(f"{related_model}_filter")
            if match == "empty":
                query = query.filter(~getattr(table, related_model).any())
            else:
                relation_names = constraint_dict.get(related_model, [])
                if not relation_names:
                    continue
                if match == "union":
                    query = (
                        query.join(related_table, getattr(table, related_model))
                        .filter(related_table.name.in_(relation_names))
                        .group_by(table.id)
                    )
                else:
                    for name in relation_names:
                        new_table = aliased(vs.models[relation_properties["model"]])
                        query = query.join(
                            new_table, getattr(table, related_model)
                        ).filter(new_table.name == name)
        if constraint_dict.get("intersect"):
            intersect_model = constraint_dict["intersect"]["type"]
            intersect_table = aliased(vs.models[intersect_model])
            query = query.join(
                intersect_table, getattr(table, f"{intersect_model}s")
            ).filter(intersect_table.id == constraint_dict["intersect"]["id"])
        return query

    def filtering(
        self, model, bulk=False, rbac="read", username=None, properties=None, **kwargs
    ):
        table, pagination = vs.models[model], kwargs.get("pagination")
        query = db.query(model, rbac, username, properties=properties)
        total_records, filtered_records = (10**6,) * 2
        if pagination and not bulk and not properties:
            total_records = query.with_entities(table.id).count()
        constraints = self.filtering_base_constraints(model, **kwargs)
        constraints.extend(table.filtering_constraints(**kwargs))
        query = self.filtering_relationship_constraints(query, model, **kwargs)
        query = query.filter(and_(*constraints))
        if bulk or properties:
            instances = query.all()
            if bulk == "object" or properties:
                return instances
            else:
                return [getattr(instance, bulk) for instance in instances]
        if pagination:
            filtered_records = query.with_entities(table.id).count()
        data = kwargs["columns"][int(kwargs["order"][0]["column"])]["data"]
        ordering = getattr(getattr(table, data, None), kwargs["order"][0]["dir"], None)
        if ordering:
            query = query.order_by(ordering())
        try:
            query_data = (
                query.limit(int(kwargs["length"])).offset(int(kwargs["start"])).all()
            )
        except OperationalError:
            return {"error": "Invalid regular expression as search parameter."}
        table_result = {
            "draw": int(kwargs["draw"]),
            "recordsTotal": total_records,
            "recordsFiltered": filtered_records,
            "data": [obj.table_properties(**kwargs) for obj in query_data],
        }
        if kwargs.get("export"):
            table_result["full_result"] = [
                obj.table_properties(**kwargs) for obj in query.all()
            ]
        if kwargs.get("clipboard"):
            table_result["full_result"] = ",".join(obj.name for obj in query.all())
        return table_result

    def get(self, model, id, **kwargs):
        if not kwargs:
            get_model = (
                "service" if model == "workflow" or "service" in model else model
            )
            kwargs = vs.properties["serialized"]["get"].get(get_model, {})
        func = "get_properties" if kwargs.pop("properties_only", None) else "to_dict"
        return getattr(db.fetch(model, id=id), func)(**kwargs)

    def get_cluster_status(self):
        return [server.status for server in db.fetch_all("server")]

    def get_credentials(self, device, optional=False, **kwargs):
        if kwargs["credentials"] == "device":
            credentials = db.get_credential(
                current_user.name, device=device, optional=optional
            )
            if not credentials:
                return
            return credentials.username, env.get_password(credentials.password)
        else:
            return kwargs["username"], kwargs["password"]

    def get_device_logs(self, device_id):
        device_logs = [
            log.name
            for log in db.fetch_all("log")
            if log.source == db.fetch("device", id=device_id).ip_address
        ]
        return "\n".join(device_logs)

    def get_device_network_data(self, device_id):
        device = db.fetch("device", id=device_id, rbac="configuration")
        return {
            property: vs.custom.parse_configuration_property(device, property)
            for property in vs.configuration_properties
        }

    def get_form_properties(self, service_id):
        form_factory.register_parameterized_form(service_id)
        return vs.form_properties[f"initial-{service_id}"]

    def get_git_content(self, force_update=False):
        env.log("info", "Starting Git Content Update")
        repo = vs.settings["app"]["git_repository"]
        if not repo:
            return
        local_path = vs.path / "network_data"
        try:
            if (local_path / ".git").exists():
                Repo(local_path).remotes.origin.pull()
            else:
                local_path.mkdir(parents=True, exist_ok=True)
                Repo.clone_from(repo, local_path)
        except Exception as exc:
            env.log("error", f"Git pull failed ({str(exc)})")
        try:
            self.update_database_configurations_from_git(force_update)
        except Exception as exc:
            env.log("error", f"Update of device configurations failed ({str(exc)})")
        env.log("info", "Git Content Update Successful")

    def get_git_history(self, device_id):
        device = db.fetch("device", id=device_id, rbac="configuration")
        repo = Repo(vs.path / "network_data")
        path = vs.path / "network_data" / device.name
        return {
            data_type: [
                {"hash": str(commit), "date": commit.committed_datetime}
                for commit in list(repo.iter_commits(paths=path / data_type))
            ]
            for data_type in vs.configuration_properties
        }

    def get_git_network_data(self, device_name, hash):
        commit, result = Repo(vs.path / "network_data").commit(hash), {}
        device = db.fetch("device", name=device_name, rbac="configuration")
        for property in vs.configuration_properties:
            try:
                file = commit.tree / device_name / property
                with BytesIO(file.data_stream.read()) as f:
                    value = f.read().decode("utf-8")
                result[property] = vs.custom.parse_configuration_property(
                    device, property, value
                )
            except KeyError:
                result[property] = ""
        return {"result": result, "datetime": commit.committed_datetime}

    def get_migration_folders(self):
        return listdir(Path(vs.migration_path))

    def get_properties(self, model, id):
        return db.fetch(model, id=id).get_properties()

    def get_report(self, service_id, runtime):
        return getattr(
            db.fetch(
                "service_report",
                allow_none=True,
                runtime=runtime,
                service_id=service_id,
            ),
            "content",
            "",
        )

    def get_report_template(self, template):
        return vs.reports[template]

    def get_result(self, id):
        return db.fetch("result", id=id).result

    def get_runtimes(self, id, display=None):
        service_alias = aliased(vs.models["service"])
        query = (
            db.query("run", properties=["runtime"])
            .join(service_alias, vs.models["run"].services)
            .filter(service_alias.id == id)
        )
        if display == "user":
            query = query.filter(vs.models["run"].creator == current_user.name)
        return sorted(((run.runtime, run.runtime) for run in query.all()), reverse=True)

    def get_service_logs(self, service, runtime, line=0, device=None):
        log_instance = db.fetch(
            "service_log", allow_none=True, runtime=runtime, service_id=service
        )
        number_of_lines = 0
        if log_instance:
            lines = log_instance.content.splitlines()
        else:
            lines = (
                env.log_queue(runtime, service, start_line=int(line), mode="get") or []
            )
            number_of_lines = len(lines)
        if device:
            device_name = db.fetch("device", id=device).name
            lines = [line for line in lines if f"DEVICE {device_name}" in line]
        return {
            "logs": "\n".join(lines),
            "refresh": not log_instance,
            "line": int(line) + number_of_lines,
        }

    def get_service_state(self, path, **kwargs):
        state, run, path_id = None, None, path.split(">")
        runtime, display = kwargs.get("runtime"), kwargs.get("display")
        output = {"runtime": runtime}
        service = db.fetch("service", id=path_id[-1], allow_none=True)
        if not service:
            raise db.rbac_error
        runs = db.query("run", rbac=None).filter(
            vs.models["run"].service_id.in_(path_id)
        )
        if display == "user":
            runs = runs.filter(vs.models["run"].creator == current_user.name)
        runs = runs.all()
        if runtime != "normal" and runs:
            if runtime == "latest":
                run = sorted(runs, key=attrgetter("runtime"), reverse=True)[0]
            else:
                run = db.fetch("run", allow_none=True, runtime=runtime)
            state = run.get_state() if run else None
        if kwargs.get("device") and run:
            output["device_state"] = {
                result.service_id: result.success
                for result in db.fetch_all(
                    "result", parent_runtime=run.runtime, device_id=kwargs.get("device")
                )
            }
        serialized_service = service.to_dict(include=["edges", "superworkflow"])
        run_properties = vs.automation["workflow"]["state_properties"]["run"]
        service_properties = vs.automation["workflow"]["state_properties"]["service"]
        if service.type == "workflow":
            serialized_service["services"] = []
            for subservice in service.services:
                properties = subservice.get_properties(include=service_properties)
                subservice_positions = subservice.positions.get(service.name, [0, 0])
                properties["x"], properties["y"] = subservice_positions
                serialized_service["services"].append(properties)
        return {
            "service": serialized_service,
            "runtimes": sorted(
                set((run.runtime, run.name) for run in runs), reverse=True
            ),
            "state": state,
            "run": run.get_properties(include=run_properties) if run else None,
            **output,
        }

    def get_session_log(self, session_id):
        return db.fetch("session", id=session_id).content

    def get_network_state(self, path, runtime=None):
        network = db.fetch("network", id=path.split(">")[-1], allow_none=True)
        if not network:
            raise db.rbac_error
        return {
            "network": network.to_dict(include=["nodes", "links"]),
            "device_results": {
                result.device_id: result.success
                for result in db.fetch_all("result", parent_runtime=runtime)
                if result.device_id
            },
        }

    def get_top_level_instances(self, type):
        result = defaultdict(list)
        constraints = [~getattr(vs.models[type], f"{type}s").any()]
        if type == "workflow":
            constraints.append(vs.models[type].shared == true())
        properties = ["id", "category", "name"]
        for instance in (
            db.query(type, properties=properties).filter(or_(*constraints)).all()
        ):
            entry = dict(zip(properties, instance))
            result[instance.category or "Other"].append(entry)
        return result

    def scan_folder(self, path=""):
        env.log("info", "Starting Scan of Files")
        root = Path(vs.file_path)
        folder = root / path.replace(">", "/").lstrip("/")
        resolved_root, resolved_folder = root.resolve(), folder.resolve()
        if not resolved_folder.is_relative_to(resolved_root):
            return {"error": "The path resolves outside of the files folder."}
        if resolved_folder != resolved_root / folder.relative_to(root) or folder.is_symlink():
            return {"error": "The scan path must be inside the files folder without symbolic links."}
        if not folder.is_dir():
            return {"alert": "This folder does not exist on the filesystem."}
        folders = [folder]
        file_model = vs.models["file"]
        files = (
            db.session.query(file_model)
            .filter(file_model.full_path.startswith(f"{folder}/", autoescape=True))
            .all()
        )
        for file in files:
            if not exists(file.full_path):
                file.status = "Not Found"
        registered_paths = {file.full_path for file in files}
        while folders:
            for entry in folders.pop().iterdir():
                if entry.is_symlink() or entry.suffix in vs.settings["files"]["ignored_types"]:
                    continue
                is_folder = entry.is_dir()
                if is_folder:
                    folders.append(entry)
                if str(entry) not in registered_paths:
                    db.factory(
                        "folder" if is_folder else "file",
                        path=f"/{entry.relative_to(root).as_posix()}",
                    )
            db.session.commit()
        env.log("info", "Scan of Files Successful")

    def get_visualization_pools(self, view):
        has_device = vs.models["pool"].devices.any()
        has_link = vs.models["pool"].links.any()
        pools = db.query("pool").filter(or_(has_device, has_link)).all()
        return [pool.base_properties for pool in pools]

    def get_workflow_results(self, path, runtime):
        run = db.fetch("run", runtime=runtime)
        service = db.fetch("service", id=path.split(">")[-1])
        state = run.state

        def rec(service, path):
            if path not in state:
                return
            progress = state[path].get("progress")
            track_progress = progress and progress["device"]["total"]
            data = {"progress": progress["device"]} if track_progress else {}
            color = "32CD32" if state[path]["result"]["success"] else "FF6666"
            result = {
                "runtime": state[path]["result"]["runtime"],
                "data": {"properties": service.base_properties, **data},
                "text": service.scoped_name,
                "a_attr": {"style": f"color: #{color};width: 100%"},
            }
            if service.type == "workflow":
                children_results = []
                for child in service.services:
                    if child.scoped_name == "Placeholder":
                        child = run.placeholder
                    child_results = rec(child, f"{path}>{child.id}")
                    if not child_results:
                        continue
                    children_results.append(child_results)
                return {
                    "children": sorted(children_results, key=itemgetter("runtime")),
                    **result,
                }
            else:
                return result

        return rec(service, path)

    def get_workflow_services(self, id, node):
        parents = db.fetch("workflow", id=id).get_ancestors()
        if node == "all":
            workflows = self.filtering(
                "workflow", bulk="object", constraints={"workflows_filter": "empty"}
            )
            return (
                [
                    {
                        "data": {"id": "standalone"},
                        "id": "standalone",
                        "text": "Standalone services",
                        "children": True,
                        "state": {"disabled": True},
                        "a_attr": {
                            "class": "no_checkbox",
                            "style": "color: #000000; width: 100%",
                        },
                        "type": "category",
                    }
                ]
                + [
                    {
                        "data": {"id": "shared"},
                        "id": "shared",
                        "text": "Shared services",
                        "children": True,
                        "state": {"disabled": True},
                        "a_attr": {
                            "class": "no_checkbox",
                            "style": "color: #FF1694; width: 100%",
                        },
                        "type": "category",
                    }
                ]
                + sorted(
                    (
                        {
                            "id": workflow.name,
                            "data": {"id": workflow.id},
                            "text": workflow.name,
                            "children": True,
                            "type": "workflow",
                            "state": {"disabled": workflow in parents},
                            "a_attr": {
                                "class": "no_checkbox" if workflow in parents else "",
                                "style": "color: #6666FF; width: 100%",
                            },
                        }
                        for workflow in workflows
                    ),
                    key=itemgetter("text"),
                )
            )
        elif node == "standalone":
            constraints = {"workflows_filter": "empty", "type": "service"}
            services = self.filtering("service", bulk="object", constraints=constraints)
            return sorted(
                (
                    {
                        "data": {"id": service.id},
                        "text": service.scoped_name,
                        "a_attr": {"style": ("color: #6666FF;" "width: 100%")},
                    }
                    for service in services
                ),
                key=itemgetter("text"),
            )
        elif node == "shared":
            constraints = {"shared": "bool-true"}
            services = self.filtering("service", bulk="object", constraints=constraints)
            return sorted(
                (
                    {
                        "data": {"id": service.id},
                        "text": service.scoped_name,
                        "a_attr": {"style": ("color: #FF1694;" "width: 100%")},
                    }
                    for service in services
                    if service.scoped_name not in ("Start", "End")
                ),
                key=itemgetter("text"),
            )
        else:
            return sorted(
                (
                    {
                        "data": {"id": service.id},
                        "text": service.scoped_name,
                        "children": service.type == "workflow",
                        "type": "workflow" if service.type == "workflow" else "service",
                        "state": {"disabled": service in parents},
                        "a_attr": {
                            "class": "no_checkbox" if service in parents else "",
                            "style": (
                                f"color: #{'FF1694' if service.shared else '6666FF'};"
                                "width: 100%"
                            ),
                        },
                    }
                    for service in db.fetch("workflow", id=node).services
                    if service.scoped_name not in ("Start", "End")
                ),
                key=itemgetter("text"),
            )

    def get_instance_tree(self, type, full_path):
        path_id = full_path.split(">")

        def rec(instance, path=""):
            path += ">" * bool(path) + str(instance.id)
            if type == "workflow":
                if instance.scoped_name in ("Start", "End"):
                    return
                elif instance.scoped_name == "Placeholder" and len(path_id) > 1:
                    instance = db.fetch(type, id=path_id[1])
            child_property = "nodes" if type == "network" else "services"
            color = "FF1694" if getattr(instance, "shared", False) else "6666FF"
            return {
                "data": {"path": path, **instance.base_properties},
                "id": instance.id,
                "state": {"opened": full_path.startswith(path)},
                "text": instance.scoped_name if type == "workflow" else instance.name,
                "children": sorted(
                    filter(
                        None,
                        [
                            rec(child, path)
                            for child in getattr(instance, child_property)
                        ],
                    ),
                    key=lambda node: node["text"].lower(),
                )
                if instance.type == type
                else False,
                "a_attr": {
                    "class": "no_checkbox",
                    "style": f"color: #{color}; width: 100%",
                },
                "type": instance.type,
            }

        return rec(db.fetch(type, id=path_id[0]))

    def load_debug_snippets(self):
        snippets = {}
        for path in Path(vs.file_path / "snippets").glob("**/*.py"):
            with open(path, "r") as file:
                snippets[path.name] = file.read()
        return snippets

    def migration_export(self, **kwargs):
        for cls_name in kwargs["import_export_types"]:
            path = Path(vs.migration_path) / kwargs["name"]
            if not exists(path):
                makedirs(path)
            with open(path / f"{cls_name}.yaml", "w") as migration_file:
                yaml.dump(
                    db.export(
                        cls_name,
                        private_properties=kwargs["export_private_properties"],
                    ),
                    migration_file,
                    default_style='"',
                )
        with open(path / "metadata.yaml", "w") as file:
            yaml.dump(
                {
                    "version": vs.server_version,
                "schema_version": EXPORT_SCHEMA_VERSION,
                "secret_encoding": "fernet" if env.fernet_encryption else "base64",
                    "export_time": datetime.now(),
                },
                file,
            )

    def migration_import(self, **kwargs):
        if not getattr(current_user, "is_admin", False):
            raise db.rbac_error
        preflight = kwargs.get("preflight_only") in (True, "true", "1")
        rejected = failure_report if preflight else self._failed_automation_import
        if kwargs.get("empty_database_before_import") in (True, "true", "on", "1"):
            return rejected(ImportCompatibilityError(
                "This importer never deletes existing data. Use an empty staging database for a replacement import."
            ))
        models = kwargs.get("import_export_types")
        if isinstance(models, str):
            models = [models]
        if not isinstance(models, (list, tuple)) or not models or not all(
            isinstance(model, str) and model in db.import_export_models for model in models
        ):
            return rejected(ImportCompatibilityError("Select one or more supported migration models."))
        models = [model for model in db.import_export_models if model in models]
        mode = kwargs.get("import_mode")
        if mode not in (None, "", "portable", "environment"):
            return failure_report(ImportCompatibilityError("Choose a supported import mode."))
        full = mode == "environment"
        if "verified_orphan_edges" in kwargs:
            return failure_report(ImportCompatibilityError(
                "Workflow orphan evidence must be staged by the operator; it cannot be submitted in the request."
            ))
        digests = []
        policy = kwargs.get("credential_policy") if mode == "portable" else None
        if policy is not None and policy != "definitions_only":
            return rejected(ImportCompatibilityError(
                "Use full environment migration to review restoring supported private values."
            ))
        if policy and {"user", "group", "file"}.intersection(models):
            return rejected(ImportCompatibilityError(
                "Portable migration cannot import users, groups or files. Use full environment for identities "
                "and transfer files separately."
            ))
        if policy and "workflow_edge" in models and "service" not in models:
            return rejected(ImportCompatibilityError(
                "Select services with workflow edges, or unselect workflow edges."
            ))
        try:
            metadata, rows = read_folder(
                vs.migration_path, kwargs.get("name"), models, allow_legacy_metadata=full,
                edge_digest=digests if full else None,
            )
        except ImportCompatibilityError as exc:
            if full and preflight:
                result = failure_report(exc)
                result["compatibility_report"].update(self._migration_version_context({}))
                return result
            return rejected(exc)
        if full:
            return self._environment_import(metadata, rows, kwargs, digests[0] if digests else None)
        return self._compatible_import(
            metadata, rows, kwargs.get("confirm_compatibility"),
            preflight=preflight, portable_policy=policy, token=kwargs.get("review_token"),
        )

    @staticmethod
    def _migration_version_context(metadata):
        metadata = metadata if isinstance(metadata, dict) else {}
        version, schema = metadata.get("version"), metadata.get("schema_version")
        version = str(version) if type(version) in (int, float, str) else "unknown"
        if not version or len(version) > 80 or not all(c.isalnum() or c in ".-+_ " for c in version):
            version = "unknown"
        return {
            "import_mode": "environment",
            "source_application": version,
            "target_application": vs.server_version,
            "source_schema": schema if type(schema) is int else "legacy",
            "target_schema": EXPORT_SCHEMA_VERSION,
        }

    def _environment_import(self, metadata, rows, kwargs, edge_digest=None):
        previous_logging = env.log_events
        preflight = kwargs.get("preflight_only") in (True, "true", "1")
        actor = current_user._get_current_object()
        actor_name, actor_id = actor.name, actor.id
        versions = self._migration_version_context(metadata)
        report = dict(versions)
        try:
            choices = resolve_choices(kwargs.get("conflict_resolutions"))
            policy = kwargs.get("credential_policy", "definitions_only")
            # Bind approval to the complete input, even when private fields were
            # omitted from the review. Only the server sees the hash input.
            source_state = review_state(metadata, rows, choices, policy, {"edge_archive_sha256": edge_digest})
            evidence = load_staged_orphan_evidence(edge_digest)
            exclusions, retained = exclude_verified_orphans(rows, evidence, edge_digest)
            report = prepare_environment(rows, choices, policy, vs, db, env, versions["source_application"])
            annotate_unverified_orphan_candidates(report, rows.get("workflow_edge", []))
            report_orphan_exclusions(report, exclusions, retained)
            report.update(versions)
            if report.get("workflow_edge_review", {}).get("conflicts"):
                report["missing_dependencies"] = [
                    "Resolve the listed workflow relationships in the source, or re-export all original dependencies. No edges were imported."
                ]
                return {
                    "alert": "Review the listed workflow edge conflicts; no records were changed.",
                    "compatibility_report": report,
                }
            permission_blockers = [
                item for item in report.get("permission_details", [])
                if item["status"] != "legacy_no_grant"
            ]
            if permission_blockers:
                report["unsupported"] = [
                    "One or more group permissions cannot be applied. Review the named entries below; no grants were changed."
                ]
                return {
                    "alert": "Review the listed group permissions; no records were changed.",
                    "compatibility_report": report,
                }
            if report["conflict_details"]:
                messages = {
                    "source_duplicate": "appears more than once with the same exact source name",
                    "source_collation_conflict": "collides with another planned name under destination database comparison rules",
                    "destination_conflict": "collides with an existing destination object",
                    "ambiguous_service_identity": "has ambiguous legacy workflow membership",
                }
                report["conflicts"] = list(dict.fromkeys(
                    f"{item['model']} {audit_label(item['name'])!r} {messages[item['type']]}."
                    for item in report["conflict_details"]
                ))
                return {"alert": "Review the listed conflicts; no records were changed.", "compatibility_report": report}
            plan = validate_import(metadata, rows, vs, db, env, actor=actor, environment=True)
            core = plan.report(vs.server_version)
            core["warnings"].extend(report.pop("warnings"))
            core["transformations"].extend(report.pop("transformations"))
            report = {**core, **report}
            state = review_state({"source_hash": source_state}, {}, choices, policy, report)
            key = current_app.secret_key
            if not key or key == "secret_key":
                raise ImportCompatibilityError("Configure a private application SECRET_KEY before approving an environment migration.")
            if preflight or kwargs.get("confirm_compatibility") not in (True, "true", "1"):
                return {
                    "response": "Review the proposed migration; no records were changed.",
                    "compatibility_report": report,
                    "review_token": review_token(key, actor_id, state),
                }
            token = kwargs.get("review_token")
            if not token or not review_token(key, actor_id, state, token):
                raise ImportCompatibilityError("This migration review expired or the inputs changed. Preview it again.")
            self._migration_import(
                None, "migrations", compatibility=plan, name="",
                import_export_types=list(rows), skip_pool_update=True, environment=True,
            )
            message = "Full environment migration succeeded; imported tasks are inactive."
            if exclusions:
                message += f" Excluded {len(exclusions)} reviewed workflow orphans."
                for record in exclusions:
                    label = dumps(record["name"], ensure_ascii=True).translate(
                        str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})
                    )
                    db.factory(
                        "changelog", severity="info", user=actor_name,
                        content=f"Full environment migration excluded workflow edge row {record['row']}, "
                                f"source ID {record['id']} ({label}): workflow, source and destination FKs were null.",
                    )
            omitted = report.get("omitted_task_associations", [])
            if omitted:
                message += f" Omitted {len(omitted)} reviewed task associations (Tasks not selected)."
                for record in omitted:
                    detail = dumps(record, ensure_ascii=True).translate(
                        str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})
                    )
                    db.factory(
                        "changelog", severity="info", user=actor_name,
                        content=f"Full environment migration omitted task association: {detail}",
                    )
            db.factory("changelog", severity="info", content=message, user=actor_name)
            db.session.commit()
            getLogger("security").info("%s (actor: %s)", message, audit_label(actor_name))
            return {"response": message, "compatibility_report": report, "applied": True}
        except db.rbac_error:
            db.session.rollback()
            raise
        except Exception as exc:
            db.session.rollback()
            if not isinstance(exc, ImportCompatibilityError):
                exc = ImportCompatibilityError(
                    f"Environment migration could not be validated or committed ({type(exc).__name__}). "
                    "No migration rows were committed. Check source model fields and destination constraints."
                )
            failure = failure_report(exc)
            details = failure["compatibility_report"]
            for field in ("warnings", "transformations"):
                if field in report:
                    details[field] = report[field]
            details.update({k: v for k, v in report.items() if k not in details})
            details.update(versions)
            if not preflight:
                getLogger("security").warning("Full environment migration failed (actor: %s)", audit_label(actor_name))
            return failure
        finally:
            env.log_events = previous_logging

    @staticmethod
    def _import_audit_message(outcome, report):
        reassignment = report.get("ownership_reassignment", {})
        creators = {
            audit_label(item["creator"]) for item in reassignment.get("original_creators", [])
        }
        groups = {
            audit_label(item["name"]) for item in report.get("group_setup", [])
        }
        # Changelog strings can be consumed by HTML clients and line-based logs.
        def plain(values):
            return ", ".join(sorted(values)[:12]).replace("&", " and ").replace("<", "[").replace(">", "]")

        message = f"Automation import {outcome}"
        if creators:
            message += f". Original creator identifiers: {plain(creators)}"
        if groups:
            message += f". Missing groups: {plain(groups)}. Review the source permissions before creating a group"
        return message

    def _failed_automation_import(self, exc, actor_name=None):
        result = failure_report(exc)
        actor = actor_name if actor_name is not None else getattr(current_user, "name", "")
        message = self._import_audit_message("failed", result["compatibility_report"])
        getLogger("security").warning("%s (actor: %s)", message, audit_label(actor))
        try:
            db.factory("changelog", severity="warning", content=message, user=actor)
            db.session.commit()
        except Exception:
            db.session.rollback()
            getLogger("security").warning("Could not persist the automation import failure in the changelog.")
        return result

    def _compatible_import(
        self, metadata, rows, confirmation, service_archive=False, preflight=False, *,
        portable_policy=None, token=None,
    ):
        previous_logging = env.log_events
        actor_name = ""
        try:
            if not getattr(current_user, "is_authenticated", False):
                raise db.rbac_error
            actor = current_user._get_current_object()
            actor_name = actor.name
            source_hash = None
            if portable_policy:
                source_hash = review_state(metadata, rows, {}, portable_policy, {})
                rows = {
                    model: [
                        {field: value for field, value in row.items() if field not in vs.private_properties_set}
                        if isinstance(row, dict) else row for row in entries
                    ] if isinstance(entries, list) else entries for model, entries in rows.items()
                }
            plan = validate_import(metadata, rows, vs, db, env, service_archive, actor=actor)
            source = plan.metadata["version"]
            report = plan.report(vs.server_version)
            if portable_policy:
                report.update(import_mode="portable", credential_policy=portable_policy)
                report["transformations"].append(
                    "Import definitions only. Provision credentials and other private values separately."
                )
                state = review_state({"source_hash": source_hash}, {}, {}, portable_policy, report)
                key = current_app.secret_key
                if not key or key == "secret_key":
                    raise ImportCompatibilityError("Configure a private application SECRET_KEY before reviewing an import.")
                if preflight:
                    return {
                        "response": "Compatibility validation passed; nothing was imported.",
                        "compatibility_report": report,
                        "review_token": review_token(key, actor.id, state),
                    }
                if confirmation not in (True, "true", "1") or not token or not review_token(key, actor.id, state, token):
                    raise ImportCompatibilityError("This review expired or the inputs changed. Select Review import again.")
            elif preflight:
                return {"response": "Compatibility validation passed; nothing was imported.", "compatibility_report": report}
            if not portable_policy and (source != vs.server_version or report["source_schema"] != EXPORT_SCHEMA_VERSION):
                if not getattr(current_user, "is_admin", False):
                    return self._failed_automation_import(ImportCompatibilityError("An administrator must review this cross-version import."))
                if confirmation is not True and confirmation != "true":
                    return {
                        "compatibility_confirmation": True,
                        "warning": f"Export app {source}, schema {report['source_schema']}; "
                        f"target app {vs.server_version}, schema {report['target_schema']}. "
                        "Validation passed. Review the report and use a staging backup before continuing.",
                        "source_version": source,
                        "target_version": vs.server_version,
                        "compatibility_report": report,
                    }
            self._migration_import(
                None, "migrations", compatibility=plan, name="",
                import_export_types=list(rows), service_import=service_archive,
                skip_pool_update=True,
            )
            message = self._import_audit_message("succeeded", report)
            db.factory("changelog", severity="info", content=message, user=actor_name)
            db.session.commit()
            getLogger("security").info("%s (actor: %s)", message, audit_label(actor_name))
            return {"response": "Import successful.", "warnings": plan.warnings, "compatibility_report": report}
        except ImportCompatibilityError as exc:
            db.session.rollback()
            return failure_report(exc) if preflight else self._failed_automation_import(exc, actor_name)
        except db.rbac_error:
            db.session.rollback()
            raise
        except Exception as exc:
            db.session.rollback()
            # The source may contain private credentials and executable scripts.
            # Do not echo source values or the database exception in responses.
            failure = ImportCompatibilityError(
                "The import could not be completed; no records were committed. "
                f"Check the selected models, credential encryption and related objects ({type(exc).__name__})."
            )
            return failure_report(failure) if preflight else self._failed_automation_import(failure, actor_name)
        finally:
            env.log_events = previous_logging

    def _migration_import(self, demo_data, folder, /, *, compatibility=None, **kwargs):
        # Explicit operator imports use one transaction; startup retains its
        # historical behavior, and demo uses its caller's transaction.
        strict = demo_data is not None or compatibility is not None
        checkpoint = db.session.flush if strict else db.session.commit
        env.log("info", "Starting Migration Import")
        env.log_events = False
        status, models = "Import successful", kwargs["import_export_types"]
        empty_database = kwargs.get("empty_database_before_import", False)
        service_import = kwargs.get("service_import", False)
        environment_import = kwargs.get("environment", False)
        if empty_database:
            db.delete_all(*models)
        relations, store = defaultdict(lambda: defaultdict(dict)), defaultdict(dict)
        start_time = datetime.now()
        folder_path = (
            Path(vs.migration_path) / kwargs["name"]
            if folder == "migrations"
            else vs.file_path / folder / kwargs["name"]
        )
        metadata = compatibility.metadata if compatibility else {}
        if not strict:
            with open(folder_path / "metadata.yaml", "r") as metadata_file:
                metadata = load_migration_yaml(metadata_file)
        if current_user and not compatibility:
            store["user"][current_user.name] = current_user
        baseline_services = ("[Shared] Start", "[Shared] End", "[Shared] Placeholder")
        if demo_data is not None:
            baseline_services += ("cluster_monitoring",)
        for service_name in baseline_services:
            service = db.fetch("service", name=service_name, allow_none=True)
            if service:
                store[service.type][service.name] = service
                store["service"][service.name] = service
        protected = set(store["service"]) if strict else set()
        for model in models:
            if compatibility:
                instances = compatibility.rows[model]
            elif demo_data is None:
                path = folder_path / f"{model}.yaml"
                if not path.exists():
                    if service_import and model == "service":
                        raise Exception("Invalid archive provided in service import.")
                    continue
                with open(path, "r") as migration_file:
                    instances = load_migration_yaml(migration_file)
            else:
                instances = demo_data[model]
            before_time = datetime.now()
            env.log("info", f"Creating {model}s")
            for instance in instances:
                if model == "service" and instance["name"] in protected:
                    continue
                if demo_data is not None and model == "file":
                    subtype = instance["type"]
                    existing_file = db.fetch(subtype, path=instance["path"], rbac=None, allow_none=True)
                    if existing_file is not None:
                        store[subtype][instance["name"]] = existing_file
                        store[model][instance["name"]] = existing_file
                        continue
                type, relation_dict = instance.pop("type", model), {}
                for related_model, relation in vs.relationships[type].items():
                    relation_dict[related_model] = instance.pop(related_model, [])
                if compatibility:
                    instance_private_properties = compatibility.private_values.get((type, instance["name"]), {})
                elif demo_data is None:
                    instance_private_properties = {
                        property: env.get_password(instance.pop(property))
                        for property in list(instance)
                        if property in vs.private_properties_set
                    }
                else:
                    instance_private_properties = {}
                try:
                    if instance["name"] in store[model]:
                        instance = store[model][instance["name"]]
                    else:
                        instance = db.factory(
                            type,
                            migration_import=True,
                            no_fetch=empty_database or strict,
                            import_mechanism=True,
                            **instance,
                        )
                        if environment_import and model in vs.rbac["rbac_models"]:
                            # Full migration restores explicit exported relationships;
                            # never inherit the importing admin's policy or force-read defaults.
                            instance.owners = []
                            for grant in vs.rbac["rbac_models"][model]:
                                setattr(instance, grant, [])
                        if compatibility and compatibility.ownership_reassignment and model in ("service", "task"):
                            # Constructors normally grant creator-group and force-read access.
                            # Explicit automation imports start with the importing user's ownership only.
                            instance.owners = [current_user._get_current_object()]
                            for grant in vs.rbac["rbac_models"].get(model, {}):
                                setattr(instance, grant, [])
                        store[model][instance.name] = instance
                        store[type][instance.name] = store[model][instance.name]
                        if model in ("device", "network"):
                            store["node"][instance.name] = store[model][instance.name]
                    relations[type][instance.name] = relation_dict
                    for property in instance_private_properties.items():
                        setattr(instance, *property)
                except Exception as exc:
                    if compatibility:
                        raise ImportCompatibilityError(f"Could not create an imported {model} record ({type}); no records were committed.") from None
                    if demo_data is not None:
                        raise ValueError(f"Could not import bundled {model} record ({type})") from exc
                    info(f"{str(instance)} could not be imported:\n{format_exc()}")
                    if service_import:
                        db.session.rollback()
                        return "Error during import; service was not imported."
                    status = {"alert": "partial import (see logs)."}
            checkpoint()
            total_time = datetime.now() - before_time
            env.log("info", f"{model.capitalize()}s created in {total_time}")
        for model, instances in relations.items():
            env.log("info", f"Setting up {model}s database relationships")
            before_time = datetime.now()
            for instance_name, related_models in instances.items():
                for property, value in related_models.items():
                    if not value:
                        continue
                    relation = vs.relationships[model][property]
                    if relation["list"]:
                        sql_value = []
                        for name in value:
                            if name not in store[relation["model"]]:
                                related_instance = db.fetch(
                                    relation["model"], name=name, allow_none=True
                                )
                                if related_instance:
                                    store[relation["model"]][name] = related_instance
                            if name in store[relation["model"]]:
                                sql_value.append(store[relation["model"]][name])
                            elif compatibility:
                                raise ImportCompatibilityError(f"A validated {property} relationship disappeared; no records were committed.", "dependency")
                    else:
                        if value not in store[relation["model"]]:
                            related_instance = db.fetch(
                                relation["model"], name=value, allow_none=True
                            )
                            if related_instance:
                                store[relation["model"]][value] = related_instance
                        sql_value = store[relation["model"]][value]
                    try:
                        setattr(store[model].get(instance_name), property, sql_value)
                    except Exception:
                        if compatibility:
                            raise ImportCompatibilityError(f"Could not attach relationship {property} for an imported {model}; no records were committed.") from None
                        if demo_data is not None:
                            raise
                        info("\n".join(format_exc().splitlines()))
                        if service_import:
                            db.session.rollback()
                            return "Error during import; service was not imported."
                        status = {"alert": "Partial Import (see logs)."}
            env.log("info", f"Relationships created in {datetime.now() - before_time}")
        checkpoint()
        if environment_import:
            # Original canonical names are exported explicitly. The usual
            # post_update() uses the first ORM parent and can silently rename
            # a legacy service which belongs to multiple workflows.
            paths = {}
            def restore_path(service):
                if service.id in paths:
                    return paths[service.id]
                if service.name in protected:
                    return service.path or str(service.id)
                parents = service.workflows
                path = f"{restore_path(parents[0])}>" if len(parents) == 1 and not service.shared else ""
                service.path = paths[service.id] = f"{path}{service.id}"
                return service.path
            for service in store["service"].values():
                restore_path(service)
        if not kwargs.get("skip_model_update"):
            before_time = datetime.now()
            env.log("info", "Starting model update")
            for model in ("user", "service", "network"):
                for instance in store[model].values():
                    if strict and model == "service" and (environment_import or instance.name in protected):
                        continue
                    instance.post_update()
            env.log("info", f"Model update done ({datetime.now() - before_time}s)")
        if environment_import:
            # Imported membership is authoritative. Do not run a destination-wide
            # dynamic filter that might add unrelated/demo inventory.
            for pool in store["pool"].values():
                for kind in pool.models:
                    setattr(pool, f"{kind}_number", len(getattr(pool, f"{kind}s")))
        if not kwargs.get("skip_pool_update"):
            before_time = datetime.now()
            env.log("info", "Starting pool update")
            for pool in store["pool"].values():
                pool.compute_pool()
            env.log("info", f"Pool update done ({datetime.now() - before_time}s)")
        checkpoint()
        env.log_events = True
        env.log("info", f"{status} (execution time: {datetime.now() - start_time}s)")
        return status

    def multiselect_filtering(self, model, **params):
        table = vs.models[model]
        query = db.query(model).filter(table.name.contains(params.get("term")))
        query = self.filtering_relationship_constraints(query, model, **params)
        query = query.filter(and_(*self.filtering_base_constraints(model, **params)))
        property = "name" if params["multiple"] else "id"
        button_html = "type='button' class='btn btn-link btn-select2'"
        return {
            "items": [
                {
                    "text": f"<button {button_html}>{result.ui_name}</button>",
                    "id": getattr(result, property),
                }
                for result in query.limit(10)
                .offset((int(params["page"]) - 1) * 10)
                .all()
            ],
            "total_count": query.count(),
        }

    def import_services(self, **kwargs):
        file = kwargs.get("file")
        if file is None:
            return self._failed_automation_import(ImportCompatibilityError("Choose an eNMS service or workflow export (.tgz)."))
        try:
            metadata, rows = read_archive(file.stream)
        except ImportCompatibilityError as exc:
            return self._failed_automation_import(exc)
        return self._compatible_import(
            metadata, rows, kwargs.get("confirm_compatibility"), service_archive=True,
            preflight=kwargs.get("preflight_only") in (True, "true", "1"),
        )

    def import_topology(self, **kwargs):
        file = kwargs["file"]
        if kwargs["replace"]:
            db.delete_all("device")
        result = self.topology_import(file)
        info("Inventory import: Done.")
        return result

    def objectify(self, model, instance):
        for property, relation in vs.relationships[model].items():
            if property not in instance:
                continue
            elif relation["list"]:
                instance[property] = [
                    db.fetch(relation["model"], name=name).id
                    for name in instance[property]
                ]
            else:
                instance[property] = db.fetch(
                    relation["model"], name=instance[property]
                ).id
        return instance

    def remove_instance(self, **kwargs):
        instance = db.fetch(kwargs["instance"]["type"], id=kwargs["instance"]["id"])
        target = db.fetch(kwargs["relation"]["type"], id=kwargs["relation"]["id"])
        if target.type == "pool" and not target.manually_defined:
            return {"alert": "Removing an object from a dynamic pool is an allowed."}
        relationship_property = getattr(target, kwargs["relation"]["relation"]["to"])
        if instance in relationship_property:
            relationship_property.remove(instance)
        else:
            return {"alert": f"{instance.name} is not associated with {target.name}."}

    def result_log_deletion(self, **kwargs):
        date_time_object = datetime.strptime(kwargs["date_time"], "%d/%m/%Y %H:%M:%S")
        date_time_string = date_time_object.strftime("%Y-%m-%d %H:%M:%S.%f")
        for model in kwargs["deletion_types"]:
            if model == "run":
                field_name = "runtime"
            elif model == "changelog":
                field_name = "time"
            session_query = db.session.query(vs.models[model]).filter(
                getattr(vs.models[model], field_name) < date_time_string
            )
            session_query.delete(synchronize_session=False)
            db.session.commit()

    @staticmethod
    @actor(max_retries=0, time_limit=float("inf"))
    @worker_session(db)
    def run(service, **kwargs):
        current_thread().name = kwargs["runtime"]
        if "path" not in kwargs:
            kwargs["path"] = str(service)
        keys = list(vs.model_properties["run"]) + list(vs.relationships["run"])
        run_kwargs = {key: kwargs.pop(key) for key in keys if kwargs.get(key)}
        for property in ("name", "labels"):
            if property in kwargs.get("form", {}):
                run_kwargs[property] = kwargs["form"][property]
        service = db.fetch("service", id=service, rbac="run")
        service.status = "Running"
        initial_payload = {
            **service.initial_payload,
            **kwargs.get("form", {}).get("initial_payload", {}),
        }
        restart_runtime = kwargs.get("restart_runtime")
        restart_run = db.fetch("run", allow_none=True, runtime=restart_runtime)
        if service.type == "workflow" and service.superworkflow and not restart_run:
            run_kwargs["placeholder"] = run_kwargs["start_service"] = service.id
            run_kwargs["path"] = str(service.superworkflow.id)
            service = service.superworkflow
            initial_payload.update(service.initial_payload)
        else:
            run_kwargs["start_service"] = service.id
        if restart_run:
            run_kwargs["restart_run"] = restart_run.id
            initial_payload = restart_run.payload
        run_kwargs["services"] = [service.id]
        service.last_run = vs.get_time()
        run = db.factory(
            "run", service=service.id, commit=True, rbac=None, **run_kwargs
        )
        run.properties, run.payload = kwargs, {**initial_payload, **kwargs}
        return run.run()

    def run_debug_code(self, **kwargs):
        result = StringIO()
        with redirect_stdout(result):
            try:
                exec(
                    kwargs["code"],
                    {
                        "controller": self,
                        "env": env,
                        "db": db,
                        "models": vs.models,
                        "vs": vs,
                    },
                )
            except Exception:
                return format_exc()
        return result.getvalue()

    def run_service(self, path, **kwargs):
        if "application" not in vs.server_data["allowed_automation"]:
            return {"error": "Runs from the UI are not allowed on this server."}
        if isinstance(kwargs.get("start_services"), str):
            kwargs["start_services"] = kwargs["start_services"].split("-")
        service_id = str(path).split(">")[-1]
        for property in ("user", "csrf_token"):
            kwargs.pop(property, None)
        if kwargs.get("form_type", "").startswith("initial-"):
            kwargs = {"form": kwargs, "parameterized_run": True}
        kwargs.update({"creator": getattr(current_user, "name", ""), "path": path})
        service = db.fetch("service", id=service_id, rbac="run")
        if service.disabled:
            return {"error": "The workflow is disabled."}
        service.check_restriction_to_owners("run")
        kwargs["runtime"] = runtime = vs.get_time()
        run_name = kwargs.get("form", {}).get("name")
        if run_name and db.fetch("run", name=run_name, allow_none=True, rbac=None):
            return {"error": "There is already a run with the same name."}
        if kwargs.get("asynchronous", True):
            if vs.settings["automation"]["use_task_queue"]:
                self.run.send(service_id, **kwargs)
            else:
                Thread(target=self.run, args=(service_id,), kwargs=kwargs).start()
        else:
            service.run(runtime=runtime)
        return {
            "service": service.serialized,
            "runtime": runtime,
            "restart": "restart_runtime" in kwargs,
            "user": current_user.name,
        }

    def run_service_on_targets(self, **kwargs):
        return self.run_service(
            kwargs["service"],
            **{f"target_{kwargs['type']}s": kwargs["targets"].split("-")},
        )

    def save_file(self, filepath, **kwargs):
        scoped_path, content = filepath.replace(">", "/"), None
        if kwargs.get("file_content"):
            with open(f"{vs.file_path}{scoped_path}", "w") as file:
                content = file.write(kwargs["file_content"])
        db.fetch("file", path=scoped_path).update()
        return content

    def save_positions(self, type, id, **kwargs):
        now = vs.get_time()
        instance = db.fetch(type, allow_none=True, id=id, rbac="edit")
        if not instance:
            return
        relation_type = "node" if type == "network" else "service"
        for id, position in kwargs.items():
            new_position = [position["x"], position["y"]]
            if "-" not in id:
                relation = db.fetch(relation_type, id=id, rbac=None)
                relation.positions[instance.name] = new_position
            elif id in instance.labels:
                instance.labels[id] = {**instance.labels[id], "positions": new_position}
        return now

    def save_profile(self, **kwargs):
        allow_password_change = vs.settings["authentication"]["allow_password_change"]
        if not allow_password_change or current_user.authentication != "database":
            kwargs.pop("password", None)
        current_user.update(**kwargs)

    def save_settings(self, **kwargs):
        vs.settings = vs.template_context["settings"] = kwargs["settings"]
        if kwargs["save"]:
            with open(vs.path / "setup" / "settings.json", "w") as file:
                dump(kwargs["settings"], file, indent=2)

    def scan_cluster(self, **kwargs):
        protocol = vs.settings["cluster"]["scan_protocol"]
        for ip_address in IPv4Network(vs.settings["cluster"]["scan_subnet"]):
            try:
                server = http_get(
                    f"{protocol}://{ip_address}/rest/is_alive",
                    timeout=vs.settings["cluster"]["scan_timeout"],
                ).json()
                if vs.settings["cluster"]["id"] != server.pop("cluster_id"):
                    continue
                db.factory("server", **{**server, **{"ip_address": str(ip_address)}})
            except ConnectionError:
                continue

    def scan_playbook_folder(self):
        playbooks = [
            [
                str(file).replace(str(vs.playbook_path), "")
                for file in Path(vs.playbook_path).glob(extension)
            ]
            for extension in ("*.yaml", "*.yml")
        ]
        return sorted(sum(playbooks, []))

    def scheduler_action(self, mode, **kwargs):
        for task in self.filtering("task", properties=["id"], form=kwargs):
            self.task_action(mode, task.id)

    def search_builder(self, type, id, text):
        property = "nodes" if type == "network" else "services"
        return [
            node.id
            for node in getattr(db.fetch(type, id=id), property)
            if text.lower() in str(node.get_properties().values()).lower()
        ]

    def search_workflow_services(self, **kwargs):
        service_alias = aliased(vs.models["service"])
        workflows = [
            workflow.name
            for workflow in db.query("workflow", properties=["name"])
            .join(service_alias, vs.models["workflow"].services)
            .filter(service_alias.scoped_name.contains(kwargs["str"].lower()))
            .distinct()
            .all()
        ]
        return ["standalone", "shared", *workflows]

    def skip_services(self, workflow_id, service_ids):
        services = [db.fetch("service", id=id) for id in service_ids.split("-")]
        workflow = db.fetch("workflow", id=workflow_id, rbac="edit")
        workflow.check_restriction_to_owners("edit")
        skip = not all(service.skip.get(workflow.name) for service in services)
        for service in services:
            service.skip[workflow.name] = skip
        workflow.update_last_modified_properties()
        return {
            "skip": "skip" if skip else "unskip",
            "update_time": workflow.last_modified,
        }

    def stop_run(self, runtime):
        run = db.fetch("run", allow_none=True, runtime=runtime)
        if run and run.status == "Running":
            if env.redis_queue:
                env.redis("set", f"stop/{runtime}", "true")
            else:
                vs.run_stop[runtime] = True
            return True

    def switch_menu(self, user_id):
        user = db.fetch("user", rbac=None, id=user_id)
        user.small_menu = not user.small_menu

    def switch_theme(self, user_id, theme):
        db.fetch("user", rbac=None, id=user_id).theme = theme

    def task_action(self, mode, task_id):
        return db.fetch("task", id=task_id, rbac="edit").schedule(mode)

    def topology_export(self, **kwargs):
        workbook = Workbook()
        filename = kwargs["export_filename"]
        if "." not in filename:
            filename += ".xls"
        for obj_type in ("device", "link"):
            sheet = workbook.add_sheet(obj_type)
            for index, property in enumerate(vs.model_properties[obj_type]):
                if property in db.dont_migrate[obj_type]:
                    continue
                sheet.write(0, index, property)
                for obj_index, obj in enumerate(db.fetch_all(obj_type), 1):
                    value = getattr(obj, property)
                    if type(value) == bytes:
                        value = str(env.decrypt(value), "utf-8")
                    sheet.write(obj_index, index, str(value))
        workbook.save(vs.file_path / "spreadsheets" / filename)

    def topology_import(self, file):
        book = open_workbook(file_contents=file.read())
        status = "Topology successfully imported."
        for obj_type in ("device", "link"):
            try:
                sheet = book.sheet_by_name(obj_type)
            except XLRDError:
                continue
            properties = sheet.row_values(0)
            for row_index in range(1, sheet.nrows):
                values = {}
                for index, property in enumerate(properties):
                    if not property:
                        continue
                    property_type = vs.model_properties[obj_type].get(property, "str")
                    func = db.field_conversion[property_type]
                    values[property] = func(sheet.row_values(row_index)[index])
                try:
                    db.factory(obj_type, **values).serialized
                except Exception as exc:
                    info(f"{str(values)} could not be imported ({str(exc)})")
                    status = "Partial import (see logs)."
            db.session.commit()
        for pool in db.fetch_all("pool", rbac="edit"):
            pool.compute_pool()
        env.log("info", status)
        return status

    def update(self, type, **kwargs):
        try:
            kwargs["must_be_new"] = kwargs.get("id") == ""
            for arg in ("name", "scoped_name"):
                if arg in kwargs:
                    kwargs[arg] = kwargs[arg].strip()
            if kwargs["must_be_new"]:
                kwargs["creator"] = kwargs["user"] = getattr(current_user, "name", "")
                for builder_type in ("workflow", "network"):
                    if not kwargs.get(f"{builder_type}s"):
                        continue
                    builder_id = kwargs[f"{builder_type}s"][0]
                    db.fetch(builder_type, id=builder_id, rbac="edit")
            instance = db.factory(type, **kwargs)
            if kwargs.get("copy"):
                db.fetch(type, id=kwargs["copy"]).duplicate(clone=instance)
            db.session.flush()
            return instance.post_update()
        except db.rbac_error:
            return {"alert": "Error 403 - Not Authorized."}
        except Exception as exc:
            db.session.rollback()
            if isinstance(exc, IntegrityError):
                alert = (
                    f"There is already a {instance.class_type} "
                    "with the same parameters."
                )
                return {"alert": alert}
            env.log("error", format_exc())
            return failure_report(exc)

    def update_all_pools(self):
        for pool in db.fetch_all("pool", rbac="edit"):
            pool.compute_pool()

    def update_database_configurations_from_git(self, force_update=False):
        path = vs.path / "network_data"
        env.log("info", f"Updating device configurations with data from {path}")
        for dir in scandir(path):
            device = db.fetch("device", allow_none=True, name=dir.name)
            timestamp_path = Path(dir.path) / "timestamps.json"
            if not device:
                continue
            try:
                with open(timestamp_path) as file:
                    timestamps = load(file)
            except Exception:
                timestamps = {}
            for property in vs.configuration_properties:
                no_update = False
                for timestamp, value in timestamps.get(property, {}).items():
                    if timestamp == "update":
                        db_date = getattr(device, f"last_{property}_update")
                        if db_date != "Never" and not force_update:
                            no_update = vs.str_to_date(value) <= vs.str_to_date(db_date)
                    setattr(device, f"last_{property}_{timestamp}", value)
                filepath = Path(dir.path) / property
                if not filepath.exists() or no_update:
                    continue
                with open(filepath) as file:
                    setattr(device, property, file.read())
        db.session.commit()
        for pool in db.fetch_all("pool"):
            if any(
                getattr(pool, f"device_{property}")
                for property in vs.configuration_properties
            ):
                pool.compute_pool()
        db.session.commit()

    def update_device_rbac(self):
        for group in db.fetch_all("group"):
            for property in vs.rbac["rbac_models"]["device"]:
                pool_property = getattr(vs.models["pool"], f"rbac_group_{property}")
                devices = (
                    db.query("device")
                    .join(vs.models["device"].pools)
                    .join(vs.models["group"], pool_property)
                    .filter(vs.models["group"].id == group.id)
                    .all()
                )
                setattr(group, f"{property}_devices", devices)

    def upload_files(self, **kwargs):
        path = f"{vs.file_path}/{kwargs['folder']}/{kwargs['file'].filename}"
        if not str(Path(path).resolve()).startswith(f"{vs.file_path}/"):
            return {"error": "The path resolves outside of the files folder."}
        kwargs["file"].save(path)

    def update_pool(self, pool_id):
        db.fetch("pool", id=int(pool_id), rbac="edit").compute_pool()

    def view_filtering(self, **kwargs):
        return {
            f"{model}s": self.filtering(model, **form, bulk="view_properties")
            for model, form in kwargs.items()
        }

    def web_connection(self, device_id, **kwargs):
        if not vs.settings["ssh"]["credentials"][kwargs["credentials"]]:
            return {"alert": "Unauthorized authentication method."}
        device = db.fetch("device", id=device_id, rbac="connect")
        port, endpoint = env.get_ssh_port(), str(uuid4())
        command = f"{vs.settings['ssh']['command']} -p {port}"
        if vs.settings["ssh"]["bypass_key_prompt"]:
            options = "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
        else:
            options = ""
        environment = {
            **{key: str(value) for key, value in vs.settings["ssh"]["web"].items()},
            "APP_ADDRESS": getenv("SERVER_URL", "https://0.0.0.0"),
            "DEVICE": str(device.id),
            "ENDPOINT": endpoint,
            "ENMS_USER": getenv("ENMS_USER", "admin"),
            "ENMS_PASSWORD": getenv("ENMS_PASSWORD", "admin"),
            "FLASK_APP": "app.py",
            "PATH": getenv("PATH", "/usr/bin:/bin"),
            "IP_ADDRESS": getattr(device, kwargs["address"]),
            "OPTIONS": options,
            "PORT": str(device.port),
            "PROTOCOL": kwargs["protocol"],
            "REDIRECTION": str(vs.settings["ssh"]["port_redirection"]),
            "USER": current_user.name,
        }
        if "authentication" in kwargs:
            credentials = self.get_credentials(device, optional=True, **kwargs)
            if not credentials:
                return {"alert": f"No credentials found for '{device.name}'."}
            environment.update(zip(("USERNAME", "PASSWORD"), credentials))
        Popen(command, shell=True, cwd=vs.path / "terminal", env=environment)
        return {
            "device": device.name,
            "port": port,
            "endpoint": endpoint,
            "redirection": vs.settings["ssh"]["port_redirection"],
        }


controller = Controller()
