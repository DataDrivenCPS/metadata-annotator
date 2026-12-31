"""Native ontology loading and validation with a fresh, local catalog."""

from rdflib import Graph, Literal, Namespace, RDF

from workbench.config import ProfileConfig
from workbench.vocabulary import Vocabulary


def test_fresh_ontology_imports_persist_and_supply_validation_shapes(tmp_path):
    dependency = tmp_path / 'dependency.ttl'
    dependency.write_text('''
        @prefix ex: <urn:native-test:> .
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
        ex:dependency a owl:Ontology .
        ex:Device a rdfs:Class ; rdfs:label "Device" .
    ''')
    root = tmp_path / 'root.ttl'
    root.write_text('''
        @prefix ex: <urn:native-test:> .
        @prefix owl: <http://www.w3.org/2002/07/owl#> .
        @prefix sh: <http://www.w3.org/ns/shacl#> .
        ex:root a owl:Ontology ; owl:imports ex:dependency .
        ex:DeviceShape a sh:NodeShape ; sh:targetClass ex:Device ;
            sh:property [ sh:path ex:name ; sh:minCount 1 ] .
    ''')
    profile = ProfileConfig(name='native-test', label='Native test', family='brick',
                            sources=[str(dependency), str(root)])
    cache = tmp_path / 'cache'
    vocab = Vocabulary(profile, cache)
    vocab.load()
    assert vocab.root_ontology == 'urn:native-test:root' and not vocab.missing_imports
    ex = Namespace('urn:native-test:')
    data = Graph().add((ex.device, RDF.type, ex.Device))
    assert not vocab.validate(data).conforms
    data.add((ex.device, ex.name, Literal('Device 1')))
    assert vocab.validate(data).conforms
    # Reopen the persistent OntoEnv catalog and graph store through BuildingMOTIF.
    closure, meta = Vocabulary(profile, cache)._resolve_closure()
    assert meta['root_ontology'] == vocab.root_ontology and not meta['missing_imports']
    assert set(closure) == set(vocab.graph())
