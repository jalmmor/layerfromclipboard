# -*- coding: utf-8 -*-
"""

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""

import os, sys, traceback

from qgis.PyQt import uic
from qgis.PyQt.QtCore import (QItemSelectionModel, QItemSelection)
from qgis.PyQt.QtWidgets import (QApplication, QDialog, QStyledItemDelegate, QComboBox, QMessageBox)

from qgis.core import (Qgis, QgsProject, QgsVectorLayer, QgsFeature, QgsField, QgsGeometry, QgsPointXY)

from .cbdatamodel import (CbDataModel, Field, ConvertError, rows_from_html)

# QgsField accepts QMetaType.Type since QGIS 3.38; QVariant.Type is gone in Qt6
if Qgis.QGIS_VERSION_INT >= 33800:
    from qgis.PyQt.QtCore import QMetaType
    _T = QMetaType.Type
    FIELD_TYPES = {Field.STRING: _T.QString, Field.INTEGER: _T.Int, Field.INTEGER64: _T.LongLong,
                   Field.DOUBLE: _T.Double, Field.DATE: _T.QDate, Field.BOOLEAN: _T.Bool}
else:
    from qgis.PyQt.QtCore import QVariant
    FIELD_TYPES = {Field.STRING: QVariant.String, Field.INTEGER: QVariant.Int, Field.INTEGER64: QVariant.LongLong,
                   Field.DOUBLE: QVariant.Double, Field.DATE: QVariant.Date, Field.BOOLEAN: QVariant.Bool}

FORM_CLASS, _ = uic.loadUiType(os.path.join(
    os.path.dirname(__file__), 'layer_from_clipboard_dialog_base.ui'))


class LayerFromClipboardDialog(QDialog, FORM_CLASS):
    def __init__(self, parent=None):
        """Constructor."""
        super(LayerFromClipboardDialog, self).__init__(parent)
        self.setupUi(self)
        self.btPaste.clicked.connect(self.paste_from_clipboard)
        self.btCreate.clicked.connect(self.create_layer)
        self.gbGeom.toggled.connect(self.updateControls)
        # The dialog is created at QGIS startup, before the project has a CRS:
        # take the project CRS each time the dialog is shown, unless the user picked another one
        self._crs_follows_project = True
        self._setting_crs = False
        self.cb_crs.crsChanged.connect(self._crs_changed)
        QgsProject.instance().cleared.connect(self._project_cleared)  # also emitted when a project is opened
        self.cb_useHtml.toggled.connect(self.optionsChanged)
        self.model = None
        self._clip_text = None
        self._clip_rows = None
        self._default_layer_name = self.ed_layerName.text()
        self.tableView.setItemDelegate(FieldTypeDelegate(self.tableView))
    def showEvent(self, event):
        self.sync_project_crs()
        super(LayerFromClipboardDialog, self).showEvent(event)

    def sync_project_crs(self):
        project_crs = QgsProject.instance().crs()
        if self._crs_follows_project and project_crs.isValid():
            self._setting_crs = True
            self.cb_crs.setCrs(project_crs)
            self._setting_crs = False

    def _crs_changed(self, crs):
        if not self._setting_crs:
            self._crs_follows_project = crs == QgsProject.instance().crs()

    def _project_cleared(self):
        self._crs_follows_project = True

    def warning(self,msg):
        QMessageBox.warning(self, self.tr(u'Paste from clipboard'), msg)

    def optionsChanged(self):
        if self._clip_text is not None:
            self.build_model()

    def updateControls(self):
        if not self.model:
            return
        for c in range(self.model.getFieldCount()):
            self.tableView.openPersistentEditor(self.model.index(0, c))
        if self.gbGeom.isChecked():
            self.updateGeomControls()

    def updateGeomControls(self):
        def find_similar_field( fields, test_list):
            test_func = (lambda a, b: a.lower() == b, lambda a, b: a.lower().startswith(t))
            for func in test_func:
                for t in test_list:
                    for i, f in enumerate(fields):
                        if func(f.name, t):
                            return i
            return 0

        fields =self.model.get_fields()
        cbx = self.cbFieldx
        cby = self.cbFieldy
        cbx.clear()
        cby.clear()
        xfield = find_similar_field(fields,('x', 'longitude', 'lon'))
        yfield = find_similar_field(fields,('y', 'latitude', 'lat'))
        for i,f in enumerate(fields):
            cbx.addItem(f.name, i)
            cby.addItem(f.name, i)
        cbx.setCurrentIndex(xfield)
        cby.setCurrentIndex(yfield)

    def __get_separators(self):
        sep = []
        if self.cb_fdTab.isChecked():
            sep.append('\t')
        if self.cb_fdComma.isChecked():
            sep.append(',')
        if self.cb_fdSpace.isChecked():
            sep.append(' ')
        if len(self.le_separator.text()) > 0:
            sep.append(self.le_separator.text())
        return sep

    def paste_from_clipboard(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        self._clip_text = clipboard.text()
        self._clip_rows = rows_from_html(mime.html()) if mime is not None and mime.hasHtml() else None
        self.cb_useHtml.setEnabled(self._clip_rows is not None)
        self.build_model()

    def build_model(self):
        rows = self._clip_rows if self.cb_useHtml.isChecked() else None
        # separators don't apply to an html table
        self.groupBox.setEnabled(rows is None)
        try:
            self.model = CbDataModel(self._clip_text,
                                     rows=rows,
                                     separators=self.__get_separators(),
                                     decimal_point=',' if self.cb_decimalSep.isChecked() else '.',
                                     header_at_first=self.cb_firstRecord.isChecked()
                                     )
        except Exception as e:
            self.model = None
            self.warning(str(e))
        self.tableView.setModel(self.model)
        self.updateControls()

    def createLayerFromData(self, layer_name, data,has_geom):

        fields = self.model.get_fields()
        crs_authid = self.cb_crs.crs().authid() if has_geom else None
        url = "Point?crs=" + crs_authid if crs_authid else "None"
        layer = QgsVectorLayer(url, layer_name, "memory")
        dp = layer.dataProvider()
        attr = [QgsField(field.name, FIELD_TYPES[field.data_type]) for field in fields
                if field.data_type != Field.SKIP]
        dp.addAttributes(attr)
        layer.updateFields()
        features = []
        for row in data:
            fet = QgsFeature()
            if has_geom:
                x, y = row[-1]
                fet.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
                fet.setAttributes(row[:-1])  # exclude the coordinates tuple
            else:
                fet.setAttributes(row)
            features.append(fet)
        dp.addFeatures(features)
        layer.updateExtents()
        QgsProject.instance().addMapLayer(layer)

    def create_layer(self):
        if self.model:
            layerName = self.ed_layerName.text().strip()
            has_geom = self.gbGeom.isChecked()
            x_field = self.cbFieldx.currentIndex() if has_geom else None
            y_field = self.cbFieldy.currentIndex() if has_geom else None
            if not layerName:
                layerName = self._default_layer_name
                self.ed_layerName.setText(layerName)
            try:
                data = self.model.convert_data(x_field, y_field)
            except ConvertError as e:
                selection = QItemSelection()
                index = self.model.index(e.row, e.col)
                selection.select(index, index)
                self.tableView.scrollTo(index)
                self.tableView.selectionModel().select(
                    selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                self.warning( str(e))
            except Exception as e:
                T, V, TB = sys.exc_info()
                s = ''.join(traceback.format_exception(T, V, TB))
                self.warning(s)
            else:
                self.createLayerFromData(layerName, data,has_geom)




class FieldTypeDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super(FieldTypeDelegate, self).__init__(parent)

    def createEditor(self, parent, option, index):
        if index.row() > 0: return
        editor = QComboBox(parent)
        for c in range(len(Field.FIELD_DATA_TYPES)):
            editor.addItem(Field.type_name(c), c)
        editor.setAutoFillBackground(True)
        return editor

    def setEditorData(self, editor, index):
        if not editor or not index.model(): return
        field = index.model().get_field(index.column())
        editor.setCurrentIndex(editor.findData(field.data_type))

    def setModelData(self, editor, model, index):
        if not editor: return
        field = index.model().get_field(index.column())
        data_type = editor.itemData(editor.currentIndex())
        field.data_type = data_type
