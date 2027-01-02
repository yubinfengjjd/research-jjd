(function () {
  if (typeof CELL_LCT_CACHED_CONFIG === "undefined") {
    return "ERROR|Missing CELL_LCT_CACHED_CONFIG";
  }

  var config = CELL_LCT_CACHED_CONFIG;

  function readJson(path) {
    var file = new File(path);
    if (!file.exists) throw new Error("JSON file does not exist: " + path);
    file.encoding = "UTF-8";
    if (!file.open("r")) throw new Error("Could not open JSON file: " + path);
    var content = file.read();
    file.close();
    if (content.length && content.charCodeAt(0) === 65279) content = content.substring(1);
    // Illustrator's ExtendScript engine does not expose JSON consistently.
    // The cache is generated locally by prepare_geometry_cache.py, so parsing
    // it as a parenthesized object literal keeps the runtime compatible with
    // older and newer Illustrator releases without another process bridge.
    return eval("(" + content + ")");
  }

  function findDocument(name) {
    for (var index = 0; index < app.documents.length; index += 1) {
      if (app.documents[index].name === name) return app.documents[index];
    }
    throw new Error("Target Illustrator document is no longer open: " + name);
  }

  function findTargetLayer(document) {
    if (!config.targetLayerName) return document.activeLayer;
    for (var index = 0; index < document.layers.length; index += 1) {
      if (document.layers[index].name === config.targetLayerName) return document.layers[index];
    }
    throw new Error("Target Illustrator layer is missing: " + config.targetLayerName);
  }

  function findNamedGroup(container, name) {
    for (var index = 0; index < container.groupItems.length; index += 1) {
      try {
        var candidate = container.groupItems[index];
        if (candidate && candidate.name === name) return candidate;
      } catch (ignoredInvalidGroup) {}
    }
    return null;
  }

  function findNamedArtwork(container, name) {
    var group = findNamedGroup(container, name);
    if (group !== null) return group;
    var collections = [container.pathItems, container.compoundPathItems];
    try { collections.push(container.textFrames); } catch (ignoredTextCollection) {}
    for (var collectionIndex = 0; collectionIndex < collections.length; collectionIndex += 1) {
      var collection = collections[collectionIndex];
      for (var index = 0; index < collection.length; index += 1) {
        try {
          var candidate = collection[index];
          if (candidate && candidate.name === name) return candidate;
        } catch (ignoredInvalidArtwork) {}
      }
    }
    return null;
  }

  function paintItemName(atom, paintIndex) {
    if (atom.kind === "text") return atom.objectName;
    if (atom.paintParts.length === 1) return atom.objectName;
    return atom.objectName + "_P" + paintIndex;
  }

  function atomIsComplete(container, atom) {
    if (findNamedArtwork(container, atom.objectName) !== null) return true;
    if (atom.kind === "text" || atom.kind === "image") return false;
    if (atom.paintParts.length === 1) return false;
    for (var paintIndex = 0; paintIndex < atom.paintParts.length; paintIndex += 1) {
      if (findNamedArtwork(container, paintItemName(atom, paintIndex)) === null) return false;
    }
    return true;
  }

  function ensureRootGroup(document, targetLayer, name) {
    var existing = null;
    for (var index = 0; index < document.groupItems.length; index += 1) {
      try {
        var candidate = document.groupItems[index];
        if (candidate && candidate.name === name) {
          existing = candidate;
          break;
        }
      } catch (ignoredInvalidGroup) {}
    }
    if (existing !== null) return existing;
    var created = targetLayer.groupItems.add();
    created.name = name;
    created.zOrder(ZOrderMethod.BRINGTOFRONT);
    return created;
  }

  function rgbColor(values) {
    var color = new RGBColor();
    color.red = values[0];
    color.green = values[1];
    color.blue = values[2];
    return color;
  }

  function pointType(value) {
    return value === "smooth" ? PointType.SMOOTH : PointType.CORNER;
  }

  function mapPoint(point, viewBox, scale, originLeft, originTop) {
    return [
      originLeft + (point[0] - viewBox[0]) * scale,
      originTop - (point[1] - viewBox[1]) * scale
    ];
  }

  function writeGeometry(pathData, destination, viewBox, scale, originLeft, originTop, forceMode) {
    var index;
    var pointCount = pathData.points.length;
    var closeRepeatedEndpoint = false;
    if (!pathData.closed && pointCount > 2) {
      var firstAnchor = pathData.points[0].a;
      var lastAnchor = pathData.points[pointCount - 1].a;
      closeRepeatedEndpoint = Math.abs(firstAnchor[0] - lastAnchor[0]) < 0.000001 &&
        Math.abs(firstAnchor[1] - lastAnchor[1]) < 0.000001;
      if (closeRepeatedEndpoint) pointCount -= 1;
    }

    // Illustrator 2026 is fastest and most stable with setEntirePath for
    // ordinary short paths, while longer paths are more reliable when their
    // cached points are appended incrementally.
    var useEntirePath = forceMode === "entire" || (forceMode !== "incremental" && pointCount <= 10);
    // Illustrator may silently merge nearly coincident anchors passed to
    // setEntirePath, leaving fewer pathPoints than the cached source and
    // causing an out-of-range PARM error when handles are assigned. Build
    // these short, tightly spaced paths incrementally so every source anchor
    // remains addressable.
    if (useEntirePath && forceMode !== "entire") {
      for (index = 1; index < pointCount; index += 1) {
        var previousMapped = mapPoint(pathData.points[index - 1].a, viewBox, scale, originLeft, originTop);
        var currentMapped = mapPoint(pathData.points[index].a, viewBox, scale, originLeft, originTop);
        var deltaX = currentMapped[0] - previousMapped[0];
        var deltaY = currentMapped[1] - previousMapped[1];
        if (Math.sqrt(deltaX * deltaX + deltaY * deltaY) < 2.0) {
          useEntirePath = false;
          break;
        }
      }
      if (useEntirePath && pathData.closed && pointCount > 1) {
        var firstMapped = mapPoint(pathData.points[0].a, viewBox, scale, originLeft, originTop);
        var lastMapped = mapPoint(pathData.points[pointCount - 1].a, viewBox, scale, originLeft, originTop);
        var closingDeltaX = firstMapped[0] - lastMapped[0];
        var closingDeltaY = firstMapped[1] - lastMapped[1];
        if (Math.sqrt(closingDeltaX * closingDeltaX + closingDeltaY * closingDeltaY) < 2.0) {
          useEntirePath = false;
        }
      }
    }
    if (useEntirePath) {
      var anchors = [];
      for (index = 0; index < pointCount; index += 1) {
        anchors.push(mapPoint(pathData.points[index].a, viewBox, scale, originLeft, originTop));
      }
      destination.setEntirePath(anchors);
    }
    for (index = 0; index < pointCount; index += 1) {
      if (!useEntirePath && index > 0 && index % 96 === 0) $.sleep(1);
      var sourcePoint = pathData.points[index];
      var destinationPoint = useEntirePath ? destination.pathPoints[index] : destination.pathPoints.add();
      var leftDirection = sourcePoint.l;
      if (closeRepeatedEndpoint && index === 0) {
        leftDirection = pathData.points[pathData.points.length - 1].l;
      }
      destinationPoint.anchor = mapPoint(sourcePoint.a, viewBox, scale, originLeft, originTop);
      destinationPoint.leftDirection = mapPoint(leftDirection, viewBox, scale, originLeft, originTop);
      destinationPoint.rightDirection = mapPoint(sourcePoint.r, viewBox, scale, originLeft, originTop);
      destinationPoint.pointType = pointType(sourcePoint.t);
    }
    destination.closed = pathData.closed || closeRepeatedEndpoint;
  }

  function writeAppearance(style, destination, scale) {
    destination.opacity = style.opacity;
    destination.evenodd = style.fillRule === "evenodd";
    destination.filled = style.filled;
    if (style.filled) destination.fillColor = rgbColor(style.fillColor);
    destination.stroked = style.stroked;
    if (style.stroked) {
      destination.strokeColor = rgbColor(style.strokeColor);
      destination.strokeWidth = style.strokeWidth * (style.nonScalingStroke ? 1 : scale);
      if (style.strokeCap === "round") destination.strokeCap = StrokeCap.ROUNDENDCAP;
      else if (style.strokeCap === "square") destination.strokeCap = StrokeCap.PROJECTINGENDCAP;
      else destination.strokeCap = StrokeCap.BUTTENDCAP;
      if (style.strokeJoin === "round") destination.strokeJoin = StrokeJoin.ROUNDENDJOIN;
      else if (style.strokeJoin === "bevel") destination.strokeJoin = StrokeJoin.BEVELENDJOIN;
      else destination.strokeJoin = StrokeJoin.MITERENDJOIN;
      destination.strokeMiterLimit = style.strokeMiterLimit;
    }
  }

  var fontResolutionCache = {};
  var fontIndexByKey = null;

  function buildFontIndex() {
    fontIndexByKey = {};
    var totalFonts = app.textFonts.length;
    for (var fontIndex = 0; fontIndex < totalFonts; fontIndex += 1) {
      try {
        var candidate = app.textFonts[fontIndex];
        var candidateFamily = (candidate.family || candidate.name || "").toLowerCase();
        var candidateName = (candidate.name || "").toLowerCase();
        var entry = {
          font: candidate,
          family: candidateFamily,
          name: candidateName,
          style: (candidate.style || "").toLowerCase()
        };
        if (candidateFamily) {
          if (!fontIndexByKey[candidateFamily]) fontIndexByKey[candidateFamily] = [];
          fontIndexByKey[candidateFamily].push(entry);
        }
        if (candidateName && candidateName !== candidateFamily) {
          if (!fontIndexByKey[candidateName]) fontIndexByKey[candidateName] = [];
          fontIndexByKey[candidateName].push(entry);
        }
      } catch (ignoredFont) {}
    }
  }

  function resolveTextFont(textStyle) {
    var preferred = textStyle.fontFamily || "Arial";
    var preferredLower = preferred.toLowerCase();
    var wantsBold = (textStyle.fontWeight || "").indexOf("bold") >= 0 || parseInt(textStyle.fontWeight, 10) >= 600;
    var wantsItalic = (textStyle.fontStyle || "").indexOf("italic") >= 0 || (textStyle.fontStyle || "").indexOf("oblique") >= 0;
    var cacheKey = preferredLower + "|" + (wantsBold ? "1" : "0") + "|" + (wantsItalic ? "1" : "0");
    if (fontResolutionCache.hasOwnProperty(cacheKey)) {
      return fontResolutionCache[cacheKey];
    }
    if (fontIndexByKey === null) {
      buildFontIndex();
    }
    var candidates = fontIndexByKey[preferredLower] || [];
    var best = null;
    var bestScore = -100000;
    for (var fontIndex = 0; fontIndex < candidates.length; fontIndex += 1) {
      var entry = candidates[fontIndex];
      var candidateFamily = entry.family;
      var candidateName = entry.name;
      var styleLower = entry.style;
      var candidateBold = styleLower.indexOf("bold") >= 0 || styleLower.indexOf("semibold") >= 0 || styleLower.indexOf("demi") >= 0;
      var candidateHeavy = styleLower.indexOf("black") >= 0 || styleLower.indexOf("heavy") >= 0;
      var candidateItalic = styleLower.indexOf("italic") >= 0 || styleLower.indexOf("oblique") >= 0;
      var candidateCondensed = styleLower.indexOf("narrow") >= 0 || styleLower.indexOf("condensed") >= 0;
      var score = 0;
      if (candidateFamily === preferredLower) score += 100;
      if (candidateName === preferredLower) score += 10;
      score += candidateBold === wantsBold ? 40 : -40;
      score += candidateItalic === wantsItalic ? 40 : -40;
      if (!wantsBold && !wantsItalic && (styleLower === "regular" || styleLower === "roman" || styleLower === "normal")) score += 30;
      if (wantsBold && styleLower === "bold") score += 30;
      if (wantsItalic && !wantsBold && styleLower === "italic") score += 30;
      if (wantsBold && wantsItalic && styleLower === "bold italic") score += 30;
      if (candidateHeavy) score -= 80;
      if (candidateCondensed) score -= 40;
      if (score > bestScore) { best = entry.font; bestScore = score; }
    }
    if (best === null) {
      try { best = app.textFonts.getByName("ArialMT"); } catch (ignoredFallbackFont) {}
    }
    fontResolutionCache[cacheKey] = best;
    return best;
  }

  function createText(atom, parent, stagingLayer, viewBox, scale, originLeft, originTop) {
    var textStyle = atom.text;
    var position = mapPoint(textStyle.position, viewBox, scale, originLeft, originTop);
    var created = stagingLayer.textFrames.pointText(position);
    try {
      created.contents = textStyle.contents;
      var range = created.textRange;
      range.characterAttributes.size = textStyle.fontSize * scale;
      range.characterAttributes.fillColor = rgbColor(textStyle.fillColor);
      var resolvedFont = resolveTextFont(textStyle);
      if (resolvedFont !== null) range.characterAttributes.textFont = resolvedFont;
      if (textStyle.letterSpacing && textStyle.fontSize) {
        range.characterAttributes.tracking = Math.round((textStyle.letterSpacing / textStyle.fontSize) * 1000);
      }
      if (textStyle.textAnchor === "middle") range.paragraphAttributes.justification = Justification.CENTER;
      else if (textStyle.textAnchor === "end") range.paragraphAttributes.justification = Justification.RIGHT;
      else range.paragraphAttributes.justification = Justification.LEFT;
      created.opacity = textStyle.opacity;
      if (textStyle.rotationDegrees) {
        created.rotate(-textStyle.rotationDegrees);
        // Illustrator 2020 exposes point-text anchors as read-only. Rotate
        // around the object center, then translate by the measured anchor
        // delta so the SVG baseline position remains invariant.
        var rotatedAnchor = created.anchor;
        created.translate(position[0] - rotatedAnchor[0], position[1] - rotatedAnchor[1]);
      }
      created.move(parent, ElementPlacement.PLACEATEND);
      created.zOrder(ZOrderMethod.BRINGTOFRONT);
      return created;
    } catch (error) {
      try { created.remove(); } catch (cleanupError) {}
      throw error;
    }
  }

  function createPaint(atom, style, parent, stagingLayer, viewBox, scale, originLeft, originTop) {
    var created;
    var index;
    if (atom.subpaths.length === 1) {
      // Prefer constructing an ordinary path directly inside its stable batch
      // group. This avoids accumulating Illustrator staging/move operations
      // during very large jobs; the older staging route remains the fallback
      // for groups that reject direct path creation.
      created = parent.pathItems.add();
      try {
        writeGeometry(atom.subpaths[0], created, viewBox, scale, originLeft, originTop);
        writeAppearance(style, created, scale);
        created.zOrder(ZOrderMethod.BRINGTOFRONT);
        return created;
      } catch (directGroupError) {
        try { created.remove(); } catch (directGroupCleanupError) {}
      }

      // Illustrator can reject direct PathItem creation inside a newly nested
      // group with PARM. Create on the owning layer, then move the finished
      // native path into its stable atom group in the same transaction.
      created = stagingLayer.pathItems.add();
      try {
        writeGeometry(atom.subpaths[0], created, viewBox, scale, originLeft, originTop);
        writeAppearance(style, created, scale);
        created.move(parent, ElementPlacement.PLACEATEND);
        created.zOrder(ZOrderMethod.BRINGTOFRONT);
        return created;
      } catch (firstError) {
        try { created.remove(); } catch (cleanupError) {}
        created = stagingLayer.pathItems.add();
        try {
          var retryMode = atom.subpaths[0].points.length <= 10 ? "incremental" : "entire";
          writeGeometry(atom.subpaths[0], created, viewBox, scale, originLeft, originTop, retryMode);
          writeAppearance(style, created, scale);
          created.move(parent, ElementPlacement.PLACEATEND);
          created.zOrder(ZOrderMethod.BRINGTOFRONT);
          return created;
        } catch (secondError) {
          try { created.remove(); } catch (secondCleanupError) {}
          // Some valid single closed paths can be constructed on the staging
          // layer but Illustrator rejects moving the bare PathItem directly
          // into a deeply nested batch group. Wrap the same native path in one
          // native group and move the group as the final compatibility fallback.
          var singleFallbackGroup = stagingLayer.groupItems.add();
          try {
            var singleFallbackPath = stagingLayer.pathItems.add();
            writeGeometry(atom.subpaths[0], singleFallbackPath, viewBox, scale, originLeft, originTop, "incremental");
            writeAppearance(style, singleFallbackPath, scale);
            singleFallbackPath.move(singleFallbackGroup, ElementPlacement.PLACEATEND);
            singleFallbackGroup.move(parent, ElementPlacement.PLACEATEND);
            singleFallbackGroup.zOrder(ZOrderMethod.BRINGTOFRONT);
            return singleFallbackGroup;
          } catch (singleFallbackError) {
            try { singleFallbackGroup.remove(); } catch (singleFallbackCleanupError) {}
            // A very short open segment can occasionally be rejected by
            // Illustrator when its anchors are appended one at a time. Make
            // one final native-path attempt with setEntirePath before giving
            // up; this preserves the cached geometry and keeps playback
            // resumable without skipping the source atom.
            var entireFallbackGroup = stagingLayer.groupItems.add();
            try {
              var entireFallbackPath = stagingLayer.pathItems.add();
              writeGeometry(atom.subpaths[0], entireFallbackPath, viewBox, scale, originLeft, originTop, "entire");
              writeAppearance(style, entireFallbackPath, scale);
              entireFallbackPath.move(entireFallbackGroup, ElementPlacement.PLACEATEND);
              entireFallbackGroup.move(parent, ElementPlacement.PLACEATEND);
              entireFallbackGroup.zOrder(ZOrderMethod.BRINGTOFRONT);
              return entireFallbackGroup;
            } catch (entireFallbackError) {
              try { entireFallbackGroup.remove(); } catch (entireFallbackCleanupError) {}
              throw entireFallbackError;
            }
          }
        }
      }
    }

    created = stagingLayer.compoundPathItems.add();
    try {
      var pendingAppearance = [];
      for (index = atom.subpaths.length - 1; index >= 0; index -= 1) {
        var compoundData = atom.subpaths[index];
        if (!compoundData.points || compoundData.points.length < 2) continue;
        var firstCompoundAnchor = compoundData.points[0].a;
        var compoundHasExtent = false;
        for (var extentIndex = 1; extentIndex < compoundData.points.length; extentIndex += 1) {
          var extentAnchor = compoundData.points[extentIndex].a;
          if (Math.abs(extentAnchor[0] - firstCompoundAnchor[0]) > 0.000001 ||
              Math.abs(extentAnchor[1] - firstCompoundAnchor[1]) > 0.000001) {
            compoundHasExtent = true;
            break;
          }
        }
        if (!compoundHasExtent) continue;
        var child = created.pathItems.add();
        try {
          writeGeometry(compoundData, child, viewBox, scale, originLeft, originTop);
        } catch (compoundFirstError) {
          try { child.remove(); } catch (compoundChildCleanupError) {}
          child = created.pathItems.add();
          var compoundRetryMode = compoundData.points.length <= 10 ? "incremental" : "entire";
          writeGeometry(compoundData, child, viewBox, scale, originLeft, originTop, compoundRetryMode);
        }
        pendingAppearance.push(child);
      }
      for (index = 0; index < pendingAppearance.length; index += 1) {
        writeAppearance(style, pendingAppearance[index], scale);
      }
      created.move(parent, ElementPlacement.PLACEATEND);
      created.zOrder(ZOrderMethod.BRINGTOFRONT);
      return created;
    } catch (error) {
      try { created.remove(); } catch (cleanupError) {}

      // Some provider SVGs contain one very large compound path with many
      // disconnected, very short subpaths. Illustrator can reject a single
      // child while constructing that compound path. Preserve the visible
      // geometry by rebuilding its subpaths as native paths in one group.
      var fallbackGroup = stagingLayer.groupItems.add();
      var directFallbackPaths = [];
      try {
        for (index = 0; index < atom.subpaths.length; index += 1) {
          var fallbackData = atom.subpaths[index];
          if (!fallbackData.points || fallbackData.points.length < 2) continue;
          var fallbackPath = stagingLayer.pathItems.add();
          try {
            writeGeometry(fallbackData, fallbackPath, viewBox, scale, originLeft, originTop);
          } catch (fallbackFirstError) {
            try { fallbackPath.remove(); } catch (fallbackCleanupError) {}
            fallbackPath = stagingLayer.pathItems.add();
            var fallbackMode = fallbackData.points.length <= 10 ? "incremental" : "entire";
            writeGeometry(fallbackData, fallbackPath, viewBox, scale, originLeft, originTop, fallbackMode);
          }
          writeAppearance(style, fallbackPath, scale);
          try {
            fallbackPath.move(fallbackGroup, ElementPlacement.PLACEATEND);
          } catch (fallbackMoveError) {
            try {
              fallbackPath.move(parent, ElementPlacement.PLACEATEND);
              directFallbackPaths.push(fallbackPath);
            } catch (fallbackParentMoveError) {
              try { fallbackPath.remove(); } catch (fallbackMoveCleanupError) {}
              fallbackPath = fallbackGroup.pathItems.add();
              writeGeometry(fallbackData, fallbackPath, viewBox, scale, originLeft, originTop, "incremental");
              writeAppearance(style, fallbackPath, scale);
            }
          }
          fallbackPath.zOrder(ZOrderMethod.BRINGTOFRONT);
        }
        fallbackGroup.move(parent, ElementPlacement.PLACEATEND);
        fallbackGroup.zOrder(ZOrderMethod.BRINGTOFRONT);
        return fallbackGroup;
      } catch (fallbackError) {
        for (var directFallbackIndex = directFallbackPaths.length - 1; directFallbackIndex >= 0; directFallbackIndex -= 1) {
          try { directFallbackPaths[directFallbackIndex].remove(); } catch (directFallbackCleanupError) {}
        }
        try { fallbackGroup.remove(); } catch (fallbackGroupCleanupError) {}
        throw fallbackError;
      }
    }
  }

  // Explicitly requested raster panels: place the local file inside a stable
  // named group, fit it to the cached SVG bounds, then embed it so the AI is
  // self-contained. The group name is the atom name, which keeps resume and
  // completeness checks identical to vector atoms.
  function createImage(atom, parent, viewBox, scale, originLeft, originTop) {
    var spec = atom.image;
    var file = new File(spec.file);
    if (!file.exists) throw new Error("Raster asset is missing: " + spec.file);
    var topLeft = mapPoint([spec.bounds[0], spec.bounds[1]], viewBox, scale, originLeft, originTop);
    var bottomRight = mapPoint([spec.bounds[2], spec.bounds[3]], viewBox, scale, originLeft, originTop);
    var width = bottomRight[0] - topLeft[0];
    var height = topLeft[1] - bottomRight[1];
    var holder = parent.groupItems.add();
    try {
      holder.name = atom.objectName;
      var placed = holder.placedItems.add();
      placed.file = file;
      placed.width = width;
      placed.height = height;
      placed.position = [topLeft[0], topLeft[1]];
      placed.embed();
      var embedded = null;
      if (holder.rasterItems.length === 1) embedded = holder.rasterItems[0];
      if (embedded === null || holder.placedItems.length !== 0) {
        throw new Error("Raster asset could not be embedded: " + spec.file);
      }
      // Re-assert geometry after embedding; some releases reset the bounds.
      embedded.width = width;
      embedded.height = height;
      embedded.position = [topLeft[0], topLeft[1]];
      embedded.name = atom.objectName + "_RASTER";
      embedded.opacity = spec.opacity;
      holder.zOrder(ZOrderMethod.BRINGTOFRONT);
      return holder;
    } catch (error) {
      try { holder.remove(); } catch (cleanupError) {}
      throw error;
    }
  }

  function placementOrigin(placement, artboard, width, height, margin) {
    var artboardWidth = artboard[2] - artboard[0];
    var artboardHeight = artboard[1] - artboard[3];
        if (placement === "bottom-center") return [artboard[0] + (artboardWidth - width) / 2, artboard[3] + margin + height];
        if (placement === "bottom-right") return [artboard[2] - margin - width, artboard[3] + margin + height];
    if (placement === "top-right") return [artboard[2] - margin - width, artboard[1] - margin];
    if (placement === "bottom-left") return [artboard[0] + margin, artboard[3] + margin + height];
    if (placement === "top-left") return [artboard[0] + margin, artboard[1] - margin];
    if (placement === "top-center") return [artboard[0] + (artboardWidth - width) / 2, artboard[1] - margin];
    if (placement === "left-center") return [artboard[0] + margin, artboard[1] - (artboardHeight - height) / 2];
    return [
      artboard[0] + (artboardWidth - width) / 2,
      artboard[1] - (artboardHeight - height) / 2
    ];
  }

  function collectExistingNames(container) {
    var names = {};
    var collections = [container.groupItems, container.pathItems, container.compoundPathItems];
    try { collections.push(container.textFrames); } catch (ignoredTextCollection) {}
    for (var c = 0; c < collections.length; c += 1) {
      var col = collections[c];
      for (var i = 0; i < col.length; i += 1) {
        try {
          var item = col[i];
          if (item && item.name) names[item.name] = true;
        } catch (ignoredItem) {}
      }
    }
    return names;
  }

  function atomIsCompleteIndexed(existingNames, atom) {
    if (existingNames[atom.objectName]) return true;
    if (atom.kind === "text" || atom.kind === "image") return false;
    if (atom.paintParts.length === 1) return false;
    for (var paintIndex = 0; paintIndex < atom.paintParts.length; paintIndex += 1) {
      if (!existingNames[paintItemName(atom, paintIndex)]) return false;
    }
    return true;
  }

  function drawBatch() {
    var payload = readJson(config.batchJsonPath);
    var targetDocument = findDocument(config.targetDocumentName);
    var targetLayer = findTargetLayer(targetDocument);
    var rootGroup = ensureRootGroup(targetDocument, targetLayer, config.rootGroupName);
    var batchGroup = findNamedGroup(rootGroup, config.batchGroupName);
    var existingNames = {};
    if (batchGroup === null) {
      batchGroup = rootGroup.groupItems.add();
      batchGroup.name = config.batchGroupName;
      batchGroup.zOrder(ZOrderMethod.BRINGTOFRONT);
    } else {
      existingNames = collectExistingNames(batchGroup);
    }

    var artboard = targetDocument.artboards[targetDocument.artboards.getActiveArtboardIndex()].artboardRect;
    var viewBox = payload.viewBox;
    var sourceWidth = viewBox[2];
    var sourceHeight = viewBox[3];
    var artboardWidth = artboard[2] - artboard[0];
    var artboardHeight = artboard[1] - artboard[3];
    var scale = Math.min(
      (artboardWidth * config.maxWidthFraction) / sourceWidth,
      (artboardHeight * config.maxHeightFraction) / sourceHeight
    );
    var destinationWidth = sourceWidth * scale;
    var destinationHeight = sourceHeight * scale;
    var margin = Math.min(28, artboardWidth * 0.025);
    var origin = placementOrigin(config.placement, artboard, destinationWidth, destinationHeight, margin);
    var perAtomRedraw = Boolean(config.perAtomRedraw) || Number(config.delayMs || 0) > 0;
    var createdCount = 0;
    var skippedCount = 0;

    for (var atomIndex = 0; atomIndex < payload.atoms.length; atomIndex += 1) {
      var atom = payload.atoms[atomIndex];
      if (atomIsCompleteIndexed(existingNames, atom)) {
        skippedCount += 1;
        continue;
      }
      var createdItems = [];
      var createdNames = [];
      try {
        if (atom.kind === "text") {
          var createdText = createText(atom, batchGroup, targetLayer, viewBox, scale, origin[0], origin[1]);
          createdText.name = atom.objectName;
          createdItems.push(createdText);
          createdNames.push(atom.objectName);
        } else if (atom.kind === "image") {
          createdItems.push(createImage(atom, batchGroup, viewBox, scale, origin[0], origin[1]));
          createdNames.push(atom.objectName);
        } else {
          for (var paintIndex = 0; paintIndex < atom.paintParts.length; paintIndex += 1) {
            var itemName = paintItemName(atom, paintIndex);
            if (existingNames[itemName]) continue;
            var createdItem = createPaint(atom, atom.paintParts[paintIndex], batchGroup, targetLayer, viewBox, scale, origin[0], origin[1]);
            createdItem.name = itemName;
            createdItems.push(createdItem);
            createdNames.push(itemName);
          }
        }
        for (var nameIndex = 0; nameIndex < createdNames.length; nameIndex += 1) {
          existingNames[createdNames[nameIndex]] = true;
        }
        createdCount += 1;
        if (perAtomRedraw) {
          app.redraw();
        }
        // Long Illustrator sessions can retain native PathPoint proxies until
        // ExtendScript collects; run periodically while preserving one session.
        if ((atomIndex + 1) % 32 === 0) $.gc();
        if (config.delayMs > 0) $.sleep(config.delayMs);
      } catch (error) {
        for (var cleanupIndex = createdItems.length - 1; cleanupIndex >= 0; cleanupIndex -= 1) {
          try { createdItems[cleanupIndex].remove(); } catch (cleanupError) {}
        }
        if (createdCount > 0 && !perAtomRedraw) {
          try { app.redraw(); } catch (ignoredPartialRedraw) {}
        }
        return [
          "PARTIAL",
          "created=" + createdCount,
          "skipped=" + skippedCount,
          "total=" + payload.atoms.length,
          "failed=" + atom.objectName,
          "message=" + error.message,
          "line=" + error.line
        ].join("|");
      }
    }
    if (createdCount > 0 && !perAtomRedraw) {
      app.redraw();
    }
    return [
      "OK",
      "created=" + createdCount,
      "skipped=" + skippedCount,
      "total=" + payload.atoms.length,
      "documentName=" + targetDocument.name
    ].join("|");
  }

  function saveAi() {
    var targetDocument = findDocument(config.targetDocumentName);
    var outputFile = new File(config.outputAi);
    var sameFile = false;
    try { sameFile = targetDocument.fullName.fsName === outputFile.fsName; } catch (error) {}
    if (sameFile) {
      targetDocument.save();
    } else {
      var options = new IllustratorSaveOptions();
      options.pdfCompatible = true;
      options.compressed = true;
      targetDocument.saveAs(outputFile, options);
    }
    return "OK|documentName=" + targetDocument.name;
  }

  function saveWorkspace() {
    var targetDocument = findDocument(config.targetDocumentName);
    try {
      targetDocument.fullName;
      targetDocument.save();
      return "OK|documentName=" + targetDocument.name + "|saved=true";
    } catch (ignoredUnsavedDocument) {
      return "OK|documentName=" + targetDocument.name + "|saved=false";
    }
  }

  function resizeArtboard() {
    // Enlarge the active artboard in place, keeping its top-left corner.
    // Only called before drawing and only when the target root group is absent,
    // so no existing artwork is moved, scaled, or covered.
    var targetDocument = findDocument(config.targetDocumentName);
    if (findNamedArtwork(targetDocument, config.rootGroupName) !== null) {
      throw new Error("ARTBOARD_RESIZE_REFUSED_ROOT_EXISTS");
    }
    var index = targetDocument.artboards.getActiveArtboardIndex();
    var rect = targetDocument.artboards[index].artboardRect;
    var width = Number(config.width), height = Number(config.height);
    if (!(width > 0) || !(height > 0)) throw new Error("ARTBOARD_SIZE_INVALID");
    if (width < rect[2] - rect[0] - 0.01 || height < rect[1] - rect[3] - 0.01) {
      throw new Error("ARTBOARD_SHRINK_REFUSED");
    }
    targetDocument.artboards[index].artboardRect = [rect[0], rect[1], rect[0] + width, rect[1] - height];
    var after = targetDocument.artboards[index].artboardRect;
    return "OK|artboard=" + index + "|width=" + (after[2] - after[0]) + "|height=" + (after[1] - after[3]);
  }

  function exportPng() {
    var targetDocument = findDocument(config.targetDocumentName);
    var options = new ExportOptionsPNG24();
    options.antiAliasing = true;
    options.transparency = false;
    options.artBoardClipping = true;
    options.horizontalScale = 100;
    options.verticalScale = 100;
    targetDocument.exportFile(new File(config.outputPng), ExportType.PNG24, options);
    return "OK|documentName=" + targetDocument.name;
  }

  function exportBundle() {
    var targetDocument = findDocument(config.targetDocumentName);
    var root = findNamedArtwork(targetDocument, config.rootGroupName);
    if (root === null) throw new Error("Canonical root group is missing: " + config.rootGroupName);
    var artboardIndex = Number(config.artboardIndex);
    if (isNaN(artboardIndex) || artboardIndex < 0 || artboardIndex >= targetDocument.artboards.length) {
      throw new Error("Canonical artboard index is invalid: " + config.artboardIndex);
    }
    var sourceRect = targetDocument.artboards[artboardIndex].artboardRect;
    var width = sourceRect[2] - sourceRect[0];
    var height = sourceRect[1] - sourceRect[3];
    var canonicalDocument = null;
    try {
      canonicalDocument = app.documents.add(targetDocument.documentColorSpace, width, height);
      canonicalDocument.artboards[0].artboardRect = [0, height, width, 0];
      var clone = root.duplicate(canonicalDocument.activeLayer, ElementPlacement.PLACEATEND);
      // Cross-document duplication uses the destination document's internal
      // coordinate origin, so source-artboard offsets cannot be translated
      // directly. Preserve the root's insets and position from the duplicate's
      // actual native bounds instead.
      // Never assume where the new artboard sits: its ruler origin depends on
      // document size. Read the rect back and place against it, then verify.
      var sourceBounds = root.visibleBounds;
      var canonicalRect = canonicalDocument.artboards[0].artboardRect;
      var desiredLeft = canonicalRect[0] + (sourceBounds[0] - sourceRect[0]);
      var desiredTop = canonicalRect[1] - (sourceRect[1] - sourceBounds[1]);
      for (var attempt = 0; attempt < 3; attempt += 1) {
        var cloneBounds = clone.visibleBounds;
        var dx = desiredLeft - cloneBounds[0], dy = desiredTop - cloneBounds[1];
        if (Math.abs(dx) <= 0.05 && Math.abs(dy) <= 0.05) break;
        clone.translate(dx, dy);
      }
      var placed = clone.visibleBounds;
      if (Math.abs(placed[0] - desiredLeft) > 0.5 || Math.abs(placed[1] - desiredTop) > 0.5) {
        throw new Error("CANONICAL_PLACEMENT_FAILED|" + placed.join(",") + "|want=" + desiredLeft + "," + desiredTop);
      }
      // The artwork must overlap the canonical artboard, or every export is blank.
      if (placed[2] <= canonicalRect[0] || placed[0] >= canonicalRect[2] ||
          placed[3] >= canonicalRect[1] || placed[1] <= canonicalRect[3]) {
        throw new Error("CANONICAL_ARTWORK_OFF_ARTBOARD|" + placed.join(",") + "|ab=" + canonicalRect.join(","));
      }

      var aiOptions = new IllustratorSaveOptions();
      aiOptions.pdfCompatible = true;
      aiOptions.compressed = true;
      canonicalDocument.saveAs(new File(config.outputAi), aiOptions);

      var svgOptions = new ExportOptionsSVG();
      // Opt-in raster panels must travel inside the public SVG; vector-only
      // jobs keep embedding disabled so any stray raster stays detectable.
      svgOptions.embedRasterImages = Number(config.expectedRasterCount || 0) > 0;
      // Text must stay real font text. Glyph subsetting embeds <font>/<glyph>
      // outline shapes (anchor-point vectors); disabling it leaves each <text>
      // referencing the installed font by name. svg_live_text.py then adds a
      // CSS family fallback and audits that no glyph outlines remain.
      svgOptions.fontSubsetting = SVGFontSubsetting.None;
      svgOptions.coordinatePrecision = 4;
      canonicalDocument.exportFile(new File(config.outputSvg), ExportType.SVG, svgOptions);

      var pngOptions = new ExportOptionsPNG24();
      pngOptions.antiAliasing = true;
      pngOptions.transparency = false;
      pngOptions.artBoardClipping = true;
      pngOptions.horizontalScale = 100;
      pngOptions.verticalScale = 100;
      canonicalDocument.exportFile(new File(config.outputPng), ExportType.PNG24, pngOptions);
      canonicalDocument.close(SaveOptions.DONOTSAVECHANGES);
      canonicalDocument = null;
      targetDocument.activate();
      return "OK|documentName=" + targetDocument.name + "|artboards=1";
    } finally {
      if (canonicalDocument !== null) {
        try { canonicalDocument.close(SaveOptions.DONOTSAVECHANGES); } catch (ignoredClose) {}
      }
      try { targetDocument.activate(); } catch (ignoredActivate) {}
    }
  }

  try {
    if (app.documents.length < 1) return "ERROR|AI_DOCUMENT_REQUIRED";
    if (config.operation === "draw") return drawBatch();
    if (config.operation === "save") return saveAi();
    if (config.operation === "saveWorkspace") return saveWorkspace();
    if (config.operation === "export") return exportPng();
    if (config.operation === "exportBundle") return exportBundle();
    if (config.operation === "resizeArtboard") return resizeArtboard();
    return "ERROR|Unsupported operation";
  } catch (error) {
    return ["ERROR", error.message, error.line].join("|");
  }
}());
