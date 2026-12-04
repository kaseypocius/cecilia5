// Max 8.6 legacy js. The patch supplies a read-only FluCoMa dataset reference.
inlets = 1;
outlets = 3;

var matchAddress = "/cecilia/mosaique/match";
var doneAddress = "/cecilia/mosaique/done";
var serverId = "0";
var tree = null;

function finiteNumber(value) {
    return typeof value === "number" && isFinite(value);
}
finiteNumber.local = 1;

function compareIds(left, right) {
    return left.corpus - right.corpus || left.slice - right.slice;
}
compareIds.local = 1;

function buildTree(points, depth) {
    if (!points.length) return null;
    var axis = depth % 3;
    points.sort(function (left, right) {
        return left.xyz[axis] - right.xyz[axis] || compareIds(left, right);
    });
    var middle = Math.floor(points.length / 2);
    return {
        point: points[middle],
        axis: axis,
        left: buildTree(points.slice(0, middle), depth + 1),
        right: buildTree(points.slice(middle + 1), depth + 1)
    };
}
buildTree.local = 1;

function search(node, xyz, count, results) {
    if (!node) return;
    var point = node.point;
    var dx = xyz[0] - point.xyz[0];
    var dy = xyz[1] - point.xyz[1];
    var dz = xyz[2] - point.xyz[2];
    var distance = dx * dx + dy * dy + dz * dz;
    var index = results.length;
    while (index > 0) {
        var prior = results[index - 1];
        if (prior.distance < distance ||
            (prior.distance === distance && compareIds(prior.point, point) <= 0)) break;
        index -= 1;
    }
    if (index < count) {
        results.splice(index, 0, { point: point, distance: distance });
        if (results.length > count) results.pop();
    }

    var side = xyz[node.axis] - point.xyz[node.axis];
    var near = side < 0 ? node.left : node.right;
    var far = side < 0 ? node.right : node.left;
    search(near, xyz, count, results);
    if (results.length < count || side * side <= results[results.length - 1].distance) {
        search(far, xyz, count, results);
    }
}
search.local = 1;

function server(id) {
    var name = String(id);
    if (!/^[a-zA-Z0-9_-]+$/.test(name)) {
        outlet(2, "Enter the Mosaïque server instance ID.");
        return;
    }
    serverId = name;
    refresh();
}

function refresh() {
    tree = null;
    var name = serverId + "Mosaique_Corpus3D";
    outlet(2, "Reading " + name + "…");
    outlet(1, "refer", name);
    outlet(1, "dump");
}

function dataset(kind, name) {
    // The patch passes the dictionary reference from FluCoMa's dump outlet.
    if (kind !== "dictionary") return;
    if (typeof name !== "string" || !name.length) return;

    tree = null;
    var points;
    try {
        var dataset = JSON.parse(new Dict(name).stringify());
        var rows = dataset.data;
        if (!rows || typeof rows !== "object" || Array.isArray(rows)) {
            outlet(2, "No Corpus3D data. Load or analyze a corpus and refresh.");
            return;
        }
        points = Object.keys(rows).reduce(function (valid, id) {
            var xyz = rows[id];
            var fields = id.match(/^(\d+)\s+(\d+)$/);
            if (fields && Array.isArray(xyz) && xyz.length === 3 && xyz.every(finiteNumber)) {
                valid.push({ id: id, corpus: Number(fields[1]), slice: Number(fields[2]), xyz: xyz });
            }
            return valid;
        }, []);
        tree = buildTree(points, 0);
    } catch (error) {
        outlet(2, "Could not read Corpus3D. Check the server ID and refresh.");
        return;
    }
    if (tree) outlet(2, "Server " + serverId + " ready. " + points.length + " slices.");
    else outlet(2, "No Corpus3D data. Load or analyze a corpus and refresh.");
}

function query(id, x, y, z, count) {
    if (!finiteNumber(id) || id !== Math.floor(id) || id < 0 || id > 2147483647) return;
    var results = [];
    if (tree && [x, y, z].every(finiteNumber) &&
        finiteNumber(count) && count === Math.floor(count) && count >= 1 && count <= 16) {
        search(tree, [x, y, z], count, results);
    }
    results.forEach(function (result, rank) {
        outlet(0, matchAddress, id, rank, result.point.id, Math.sqrt(result.distance));
    });
    outlet(0, doneAddress, id, results.length);
}
